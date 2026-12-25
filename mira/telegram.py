"""Telegram front end. Same commands and agent as the terminal, plus buttons.

- Only one user ID is served, in a private chat. Everyone else is ignored without a reply.
- Long polling: the laptop asks Telegram for messages, so no port is opened to the internet.
- A message that waited while Mira was off is never acted on ("in 20 min" would mean the wrong time).
- Text is sent plain, with link previews off.
"""
import json
import logging
import re
import threading
import time
import urllib.error
import urllib.request

from .config import ConfigError, read_secret

log = logging.getLogger("mira")
API = "https://api.telegram.org"
POLL = 10              # seconds Telegram holds an empty request open; also how long Ctrl+C can take on Windows
STALE = 120            # seconds
MAX_TEXT = 4000        # Telegram's limit is 4096


class TelegramError(Exception):
    """Can't continue without him (bad token, bot blocked, second copy running)."""


class Unreachable(Exception):
    """Temporary: network trouble or Telegram asking to slow down."""

    def __init__(self, text, wait=0):
        super().__init__(text)
        self.wait = wait


def settings():
    return read_secret("telegram_bot_token", "TELEGRAM_BOT_TOKEN"), read_secret("telegram_user_id")


class Bot:
    def __init__(self, token):
        if not re.fullmatch(r"\d+:[\w-]{20,}", token):
            raise ConfigError("telegram_bot_token in secrets.toml doesn't look like a bot token.")
        self._base = f"{API}/bot{token}/"

    def call(self, method, _timeout=20, **params):
        # The URL holds the token, so no error from here may include it.
        req = urllib.request.Request(self._base + method, json.dumps(params).encode(),
                                     {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=_timeout) as r:
                return json.load(r)["result"]
        except urllib.error.HTTPError as e:
            try:
                info = json.load(e)
            except (ValueError, OSError):
                info = {}
            why = str(info.get("description", ""))[:200]
            if e.code in (401, 404):
                raise TelegramError("Telegram rejected the bot token. Check telegram_bot_token in secrets.toml.") from None
            if e.code == 409:
                raise TelegramError("another program is using this bot token.") from None
            if e.code == 429:
                raise Unreachable("Telegram asked to slow down", (info.get("parameters") or {}).get("retry_after", 5)) from None
            if e.code >= 500:
                raise Unreachable(f"Telegram error {e.code}") from None
            raise ValueError(f"{method} was refused ({e.code}): {why}") from None
        except (OSError, ValueError, KeyError) as e:
            raise Unreachable(f"can't reach Telegram ({type(e).__name__})") from None


def split_text(text):
    parts = []
    while len(text) > MAX_TEXT:
        cut = text.rfind("\n", 0, MAX_TEXT)
        cut = cut if cut > MAX_TEXT // 2 else MAX_TEXT
        parts.append(text[:cut])
        text = text[cut:].lstrip("\n")
    return parts + [text]


def make_front(base):
    """Built from the terminal class, so every command behaves the same in both."""

    class TelegramFront(base):
        def __init__(self, cfg, db, clock, brain, bot, user_id, **tools):
            super().__init__(cfg, db, clock, brain, out=self.send, **tools)
            self.bot, self.user, self.stopped = bot, user_id, threading.Event()

        # --- sending -----------------------------------------------------------------
        def send(self, text, buttons=None, tries=3):
            """Raises if it can't be delivered, so a reminder stays due and is sent again."""
            parts = split_text(str(text).strip("\a\n ") or "(empty)")
            for i, part in enumerate(parts):
                extra = {"reply_markup": {"inline_keyboard": buttons}} if buttons and i == len(parts) - 1 else {}
                for left in range(tries - 1, -1, -1):
                    try:
                        self.bot.call("sendMessage", chat_id=self.user, text=part,
                                      link_preview_options={"is_disabled": True}, **extra)
                        break
                    except Unreachable as e:
                        if not left:
                            raise
                        time.sleep(min(e.wait or 1, 30))

        def show(self, o):
            self.token = o.token
            rows = [[{"text": label[:60], "callback_data": f"p:{o.token}:{i}"}] for i, label in enumerate(o.options)]
            if o.link:
                rows.insert(0, [{"text": "Open in WhatsApp", "url": o.link}])
            if o.undo_id:
                rows.append([{"text": "Undo", "callback_data": f"u:{o.undo_id}"}])
            self.send(o.message, rows)

        def show_turn(self, t):
            for o in t.outcomes:
                self.show(o)
            if t.say:
                self.send(t.say)
            if t.problem:
                self.send(f"[{t.problem}]")

        def notify(self, row, late):
            due = int(self.a.reminders.due(row).timestamp())
            b = lambda text, act: {"text": text, "callback_data": f"r:{row['id']}:{due}:{act}"}
            # One try only: the scheduler itself retries every few seconds.
            self.send(f"⏰ {row['text']}" + (" (late, I was off)" if late else ""),
                      ([[{"text": "Open in WhatsApp", "url": row["link"]}]] if row["link"] else []) +
                      [[b("Done", "done"), b("10 min", "10")], [b("1 hour", "60"), b("Tomorrow 9 am", "9am")]], tries=1)

        def remembered(self, facts):
            try:
                self.send("🧠 Remembered: " + "; ".join(facts) + "\n/memory to change it")
            except (Unreachable, ValueError) as e:
                log.warning("Couldn't show a saved fact: %s", e)

        # --- receiving ------------------------------------------------------------------
        def update(self, u):
            if "callback_query" in u:
                return self._button(u["callback_query"])
            m = u.get("message") or {}
            if (m.get("from") or {}).get("id") != self.user or (m.get("chat") or {}).get("type") != "private":
                return None
            text = m.get("text")
            if not text:
                return self.send("I can only read text for now.")
            if self.clock_now() - m.get("date", 0) > STALE:
                short = text if len(text) <= 100 else text[:100] + "…"
                return self.send(f"I was off when you sent \"{short}\", so I didn't do anything with it. "
                                 "Send it again if you still want it.")
            if any(k in m for k in ("forward_origin", "forward_from", "forward_date", "via_bot")):
                self._typing()
                return self.show_turn(self.agent.handle(text, forwarded=True))
            if text.startswith("/"):
                head, _, rest = text.partition(" ")
                head = head.split("@")[0].lower()
                if head in ("/quit", "/exit"):
                    return self.send("I can only be stopped on the laptop: Ctrl+C in my window, or python -m mira --stop.")
                text = "/help" if head == "/start" else f"{head} {rest}".strip()
            else:
                self._typing()
            self.handle(text)

        def clock_now(self):
            return time.time()

        def _typing(self):
            try:
                self.bot.call("sendChatAction", chat_id=self.user, action="typing", _timeout=5)
            except (Unreachable, ValueError):
                pass

        def _button(self, q):
            if (q.get("from") or {}).get("id") != self.user:
                return
            for method, params in (
                    ("answerCallbackQuery", {"callback_query_id": q.get("id")}),
                    ("editMessageReplyMarkup", {"chat_id": self.user, "message_id": (q.get("message") or {}).get("message_id"),
                                                "reply_markup": {"inline_keyboard": []}})):
                try:   # cosmetic: stops the spinner and removes used buttons
                    self.bot.call(method, **params)
                except (Unreachable, ValueError):
                    pass
            data = str(q.get("data", ""))
            if m := re.fullmatch(r"p:([0-9a-f]+):(\d)", data):
                self.show_turn(self.agent.press(m[1], int(m[2])))
            elif m := re.fullmatch(r"u:(\d+)", data):
                self.a.new_turn()
                self.show(self.a.undo(int(m[1])))
            elif m := re.fullmatch(r"r:(\d+):(\d+):(done|10|60|9am)", data):
                self.a.new_turn()
                self.show(self.a.fired_button(int(m[1]), int(m[2]), m[3]))

        # --- loop --------------------------------------------------------------------------
        def run(self):
            pause = 1
            while not self.stopped.is_set():
                try:
                    updates = self.bot.call("getUpdates", _timeout=POLL + 10, timeout=POLL,
                                            offset=self.db.get_state("telegram_offset", 0),
                                            allowed_updates=["message", "callback_query"])
                    pause = 1
                except Unreachable as e:
                    log.warning("%s, trying again", e)
                    self.stopped.wait(max(pause, e.wait))
                    pause = min(pause * 2, 60)
                    continue
                for u in updates:
                    # Saved first: after a crash a message is lost at worst, never carried out twice.
                    self.db.set_state("telegram_offset", u["update_id"] + 1)
                    try:
                        self.update(u)
                    except TelegramError:
                        raise
                    except Unreachable as e:
                        log.warning("A reply wasn't delivered: %s", e)
                    except Exception:
                        log.exception("Something went wrong with one message")
                        try:
                            self.send("Something went wrong with that one. The details are in my window.")
                        except (Unreachable, ValueError):
                            pass

    return TelegramFront


COMMANDS = [("reminders", "What's coming up"), ("notes", "Your notes"), ("memory", "What I know about you"),
            ("undo", "Reverse the last change"), ("wrong", "Mark my last answer as a mistake"),
            ("status", "Model and memory"), ("wake", "Load the model"), ("sleep", "Unload the model and close LM Studio"),
            ("new", "Summarise and start fresh"), ("help", "Everything I can do")]


def connect(cfg, db, clock, brain, **tools):
    from .cli import Terminal
    token, user = settings()
    if not token:
        raise ConfigError("no telegram_bot_token in secrets.toml yet. See README.md.")
    if not re.fullmatch(r"\d+", user):
        raise ConfigError("no telegram_user_id in secrets.toml yet. Run: python -m mira --telegram-setup")
    bot = Bot(token)
    try:
        name = bot.call("getMe")["username"]
        bot.call("setMyCommands", commands=[{"command": c, "description": d} for c, d in COMMANDS])
        print(f"Connected as @{name}.")
    except (Unreachable, ValueError) as e:
        print(f"Telegram isn't reachable yet ({e}). I'll keep trying.")
    return make_front(Terminal)(cfg, db, clock, brain, bot, int(user), **tools)


def setup(ask=input, out=print, seconds=120):
    """Shows who writes to the bot, so he can copy his own ID. Saves and answers nothing."""
    try:
        token, _ = settings()
        if not token:
            out("Put telegram_bot_token in secrets.toml first. See README.md.")
            return 2
        bot = Bot(token)
        out(f"Send any message to @{bot.call('getMe')['username']} on Telegram now. Waiting up to 2 minutes...")
        end, offset = time.monotonic() + seconds, 0
        while time.monotonic() < end:
            for u in bot.call("getUpdates", _timeout=35, timeout=min(10, seconds), offset=offset, allowed_updates=["message"]):
                offset = u["update_id"] + 1
                who = (u.get("message") or {}).get("from")
                if who:
                    name = " ".join(filter(None, [who.get("first_name"), who.get("last_name")]))
                    out(f"\nMessage from {name}"
                        + (f" (@{who['username']})" if who.get("username") else "")
                        + f"\nIf that is you, put this line in secrets.toml:\n\ntelegram_user_id = \"{who['id']}\"\n")
                    bot.call("getUpdates", offset=offset, timeout=0)
                    return 0
        out("Nothing arrived. Check that you messaged the right bot, then try again.")
        return 1
    except (ConfigError, TelegramError, Unreachable, ValueError) as e:
        out(f"Setup problem: {e}")
        return 2

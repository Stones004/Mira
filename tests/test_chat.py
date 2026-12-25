import json
import random
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
import pytest
from mira.brain import BrainError, BrainPool, BrainUnavailable, FakeBrain, LMStudioBrain
from mira.chat import Chat
from mira.cli import Terminal
from mira.config import BrainConfig, Config, ConfigError, load_config
from mira.context import MessageTooLong, TokenCounter, build

CFG = Config(brains=())


def make(db, clock, a, script=None):
    b = FakeBrain(script)
    return Chat(CFG, db, clock, b, TokenCounter(), a), b


# --- config -------------------------------------------------------------------
@pytest.mark.parametrize("url", ["http://localhost:1234/v1", "http://LOCALHOST:1/v1",
                                 "http://192.168.1.5:1234/v1", "https://api.example.com/v1"])
def test_only_loopback(url):
    with pytest.raises(ConfigError):
        BrainConfig("x", url, "m")


def test_example_config_loads():
    from mira.config import ROOT
    c = load_config(ROOT / "config.example.toml")
    assert c.brains[0].base_url == "http://127.0.0.1:1234/v1"


# --- brains ---------------------------------------------------------------------
def test_pool_moves_on_only_when_unreachable():
    down, up = FakeBrain([BrainUnavailable("off")]), FakeBrain(["hi"], "acer")
    assert BrainPool([down, up]).chat([]).brain == "acer"
    up2 = FakeBrain()
    with pytest.raises(BrainError):
        BrainPool([FakeBrain([BrainError("bad model")]), up2]).chat([])
    assert up2.calls == []


@pytest.fixture
def server():
    seen = []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass

        def send(self, code, obj):
            body = json.dumps(obj).encode()
            self.send_response(code); self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

        def do_GET(self):
            self.send(200, {"object": "list", "data": [{"id": "qwen3.5-4b", "object": "model"}]})

        def do_POST(self):
            req = json.loads(self.rfile.read(int(self.headers["Content-Length"]))); seen.append(req)
            if req["model"] != "qwen3.5-4b":
                return self.send(400, {"error": {"message": "model not found"}})
            self.send(200, {"id": "1", "object": "chat.completion", "created": 1, "model": req["model"],
                            "choices": [{"index": 0, "finish_reason": "stop",
                                         "message": {"role": "assistant", "content": " hey "}}],
                            "usage": {"prompt_tokens": 42, "completion_tokens": 1, "total_tokens": 43}})

    s = HTTPServer(("127.0.0.1", 0), H); threading.Thread(target=s.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{s.server_port}/v1", seen
    s.shutdown()


def test_wire_format(server, monkeypatch):
    for v in ("HTTP_PROXY", "http_proxy", "ALL_PROXY"):
        monkeypatch.setenv(v, "http://127.0.0.1:9")  # a system proxy must be ignored
    url, seen = server
    b = LMStudioBrain(BrainConfig("t", url, "qwen3.5-4b"))
    r = b.chat([{"role": "user", "content": "x"}], schema={"type": "object"})
    assert (r.text, r.prompt_tokens) == ("hey", 42)
    assert seen[0]["reasoning_effort"] == "none"
    assert seen[0]["response_format"]["json_schema"]["schema"] == {"type": "object"}
    assert b.models() == ["qwen3.5-4b"]
    with pytest.raises(BrainError):
        LMStudioBrain(BrainConfig("t", url, "typo")).chat([{"role": "user", "content": "x"}])


def test_server_off():
    with pytest.raises(BrainUnavailable):
        LMStudioBrain(BrainConfig("t", "http://127.0.0.1:9/v1", "m")).chat([{"role": "user", "content": "x"}])


# --- context ----------------------------------------------------------------------
def test_always_fits_and_never_drops_persona_or_message(clock):
    rng = random.Random(1); word = lambda n: " ".join(rng.choice(["alpha", "नमस्ते", "xy"]) for _ in range(n))
    for _ in range(150):
        c = TokenCounter(); c.scale = rng.uniform(0.7, 2)
        msg = "MSG " + word(rng.randint(1, 150))
        recent = [{"role": ["user", "assistant"][i % 2], "content": word(rng.randint(1, 200))}
                  for i in range(rng.randint(0, 30))]
        try:
            b = build(CFG, c, persona="PERSONA " * 100, message=msg, now=clock.now(), recent=recent,
                      facts=[word(20)] * 30, summary=word(900), tool_results=word(2000), upcoming=[word(9)] * 20)
        except MessageTooLong:
            continue
        assert b.tokens <= 4096 - 700
        assert b.messages[0]["content"].startswith("PERSONA") and b.messages[-1]["content"].startswith(msg)
        assert [m["role"] for m in b.messages[:2]] == ["system", "user"]


def test_time_comes_last(clock):
    b = build(CFG, TokenCounter(), persona="P", message="what day is it", now=clock.now(), summary="S", facts=["F"])
    assert "11:00" not in b.messages[0]["content"]
    assert b.messages[-1]["content"].endswith("[NOW: Thursday 24 December 2026, 11:00 AM, morning]")


def test_full_date_always_and_calendar_only_when_it_matters(clock):
    def tail(m):
        return build(CFG, TokenCounter(), persona="P", message=m, now=clock.now()).messages[-1]["content"]
    assert "24 December" in tail("hey mira, how's it going?") and "Christmas Day" not in tail("hey mira")
    assert "Tomorrow, Friday 25 December 2026: Christmas Day" in tail("anything special tomorrow?")
    clock.advance(days=1)
    assert "Today is Christmas Day" in tail("hello mira")


def test_huge_message_is_refused_not_cut(clock):
    with pytest.raises(MessageTooLong):
        build(CFG, TokenCounter(), persona="P", message="word " * 9000, now=clock.now())


# --- chat and summary ----------------------------------------------------------------
def test_history_survives_restart_and_failure_saves_nothing(db, clock, a):
    chat, _ = make(db, clock, a, ["hello", BrainUnavailable("off")])
    chat.say("hi")
    with pytest.raises(BrainUnavailable):
        chat.say("lost?")
    chat2, b2 = make(db, clock, a)
    chat2.say("again")
    assert [m["content"] for m in b2.calls[0]["messages"][1:3]] == ["hi", "hello"]
    assert len(chat2.recent()) == 4


def test_summary_triggers_at_80_percent_and_keeps_newest(db, clock, a):
    chat, b = make(db, clock, a, ["r " * 200] * 100)
    n = 0
    while not (chat._recent_tokens(chat.recent()) >= 0.8 * CFG.recent_tokens):
        assert chat.summarise() is False
        chat.say(f"message {n} " + "w " * 100); n += 1
    b.script = ["NOTES"]
    assert chat.summarise() and chat.summary() == "NOTES"
    rows = chat.recent()
    assert rows[0]["role"] == "user" and f"message {n-1} " in rows[-2]["content"]
    chat.say("next")
    assert "NOTES" in b.calls[-1]["messages"][0]["content"]


def test_failed_summary_loses_nothing(db, clock, a):
    chat, b = make(db, clock, a, ["x " * 900] * 3)
    chat.say("one"); before = chat.recent(); b.script = [BrainUnavailable("off")]
    assert chat.summarise(force=True) is False and chat.recent() == before


def test_new_folds_everything_even_a_backlog(db, clock, a):
    chat, b = make(db, clock, a, ["z " * 1200] * 8)
    for i in range(8):
        chat.say(f"m{i}")
    calls = len(b.calls); assert chat.summarise(force=True) and chat.recent() == []
    assert len(b.calls) - calls > 1
    assert all(TokenCounter().messages(c["messages"]) <= 4096 - 400 for c in b.calls[calls:])


# --- terminal -----------------------------------------------------------------------------
def test_terminal_walkthrough(db, clock):
    out = []; t = Terminal(CFG, db, clock, FakeBrain(['{"tasks": [], "chat_only": true}', "hey you"]), out.append)
    for line in ["hi", "/remind revise | at 7", "1", "/move last | 8", "/reminders", "/cancel 1", "1",
                 "/undo", "/snooze banana", "/remind", "/nope", "/new", "/summary"]:
        assert t.handle(line)
    text = "\n".join(out)
    for want in ["Mira: hey you", "1) today 7:00 pm", "Moved 'revise' to today 8:00 pm", "Cancelled: 'revise'",
                 "back to today 8:00 pm", "I didn't get that length", "Fresh start."]:
        assert want in text, want
    assert t.handle("/quit") is False

import json
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from datetime import date
import pytest
from mira import cli, engine as E
from mira.brain import FakeBrain, NotReady
from mira.config import BrainConfig, Config
from mira.engine import Engine, ManagedBrain
from mira.timeparse import _calendar


class LMS:
    """Pretends to be the lms command and LM Studio's server state."""

    def __init__(self, monkeypatch, state="off", vram=5000, ram=8000):
        self.state, self.cmds, self.load_code = state, [], 0
        self.studio, self.others, self.window, self.stubborn = [], [], False, False
        monkeypatch.setattr(E, "studio_tasks", lambda: list(self.studio)); monkeypatch.setattr(E, "has_open_window", lambda p: self.window)
        monkeypatch.setattr(Engine, "_others", lambda s: self.others); monkeypatch.setattr(E.time, "sleep", lambda n: None)
        monkeypatch.setattr(E, "free_vram_mb", lambda: vram); monkeypatch.setattr(E, "free_ram_mb", lambda: ram)
        monkeypatch.setattr(E, "run", self.run); monkeypatch.setattr(Engine, "lms", staticmethod(lambda: "lms"))
        monkeypatch.setattr(Engine, "state", lambda s: self.state)
        self.e = Engine(Config(brains=()), BrainConfig("t", "http://127.0.0.1:1234/v1", "qwen3.5-4b"))
        self.woke = 0
        def w(): self.woke += 1
        self.e.on_wake = w

    def run(self, args, timeout):
        if args[0] == "taskkill":
            self.cmds.append(args)
            if "/F" in args and not self.stubborn: self.studio = []
            return 0, ""
        self.cmds.append(args[1:])
        if args[1:3] == ["server", "start"]: self.state = "empty"; self.studio = self.studio or [("LM Studio.exe", 5, 700.0), ("LM Studio.exe", 6, 100.0)]
        if args[1:3] == ["server", "stop"]: self.state = "off"
        if args[1] == "load" and self.load_code == 0: self.state = "ready"
        if args[1] == "unload": self.state = "empty"
        return self.load_code if args[1] == "load" else 0, "boom"


def test_starts_server_on_loopback_and_loads_with_idle_limit(monkeypatch):
    m = LMS(monkeypatch); m.e.ensure()
    assert m.cmds[0] == ["server", "start", "--bind", "127.0.0.1", "-p", "1234"]
    assert m.cmds[1] == ["load", "qwen3.5-4b", "--gpu", "max", "-c", "4096", "--ttl", "900",
                         "--identifier", "qwen3.5-4b", "-y"]
    assert m.woke == 1
    m.e.ensure(); assert len(m.cmds) == 2


def test_already_loaded_does_nothing(monkeypatch):
    m = LMS(monkeypatch, "ready", vram=100); m.e.ensure(); assert m.cmds == [] and m.woke == 0


@pytest.mark.parametrize("vram,ram,word", [(1200, 9000, "graphics memory"), (5000, 700, "of memory")])
def test_no_room_means_no_load(monkeypatch, vram, ram, word):
    m = LMS(monkeypatch, vram=vram, ram=ram)
    with pytest.raises(NotReady, match=word):
        m.e.ensure()
    assert m.cmds == [] and m.woke == 0


def test_failed_load_is_reported(monkeypatch):
    m = LMS(monkeypatch, "empty"); m.load_code = 1
    with pytest.raises(NotReady, match="couldn't load"):
        m.e.ensure()


def test_background_step_never_wakes_it(monkeypatch):
    m = LMS(monkeypatch, "empty"); b = ManagedBrain(FakeBrain(["x"]), m.e); got = []
    def job():
        try: b.chat([])
        except NotReady as e: got.append(str(e))
    t = threading.Thread(target=job, name="mira-background"); t.start(); t.join()
    assert got == ["The model is asleep."] and m.cmds == []
    assert b.chat([]).text == "x"


def test_idle_unload_is_noticed(monkeypatch):
    m = LMS(monkeypatch, "ready"); m.e.ensure(); m.state = "empty"; m.e.checked -= 120
    m.e.ensure(); assert m.cmds[-1][0] == "load"


def test_sleep_unloads_and_closes_lm_studio(monkeypatch):
    m = LMS(monkeypatch); m.e.ensure(); m.cmds.clear()
    assert m.e.sleep() == "Model unloaded and LM Studio closed. That freed about 800 MB of memory."
    assert m.cmds == [["unload", "qwen3.5-4b"], ["server", "stop"], ["taskkill", "/IM", "LM Studio.exe"],
                      ["taskkill", "/F", "/T", "/IM", "LM Studio.exe"]]
    assert "already asleep" in m.e.sleep()
    m.e.ensure(); assert m.state == "ready"          # wakes from fully closed


def test_sleep_closes_it_even_if_he_opened_it_or_it_idled(monkeypatch):
    m = LMS(monkeypatch, "empty"); m.studio = [("LM Studio.exe", 5, 700.0)]; m.window = True
    assert "LM Studio closed" in m.e.sleep() and m.studio == []
    m.studio = [("LM Studio.exe", 5, 700.0)]; m.state = "off"      # server off, program still open
    assert "LM Studio closed" in m.e.sleep()


def test_never_closed_while_another_model_is_loaded(monkeypatch):
    m = LMS(monkeypatch); m.e.ensure(); m.others = ["chandra-ocr"]
    assert "chandra-ocr" in m.e.sleep() and m.studio and ["server", "stop"] not in m.cmds


def test_says_so_if_it_will_not_close(monkeypatch):
    m = LMS(monkeypatch); m.e.ensure(); m.stubborn = True; assert "didn't close" in m.e.sleep()


def idle(m): m.e.used -= 15 * 60 + 60


def test_idle_close_only_if_she_opened_it(monkeypatch):
    m = LMS(monkeypatch); m.e.ensure(); assert not m.e.close_if_idle()
    idle(m); m.state = "empty"; assert m.e.close_if_idle() and m.studio == []
    m = LMS(monkeypatch, "empty"); m.studio = [("LM Studio.exe", 5, 700.0)]
    m.e.ensure(); idle(m); assert not m.e.close_if_idle() and m.studio
    m = LMS(monkeypatch); m.studio = [("LM Studio.exe", 5, 700.0)]      # open, only its server was off
    m.e.ensure(); idle(m); assert not m.e.close_if_idle() and m.studio


def test_idle_close_leaves_an_open_window_alone(monkeypatch):
    m = LMS(monkeypatch); m.e.ensure(); idle(m); m.window = True
    assert not m.e.close_if_idle() and m.studio
    m.window = False; assert not m.e.close_if_idle()       # it's his from now on


def test_stopping_mira_closes_what_she_opened(monkeypatch):
    m = LMS(monkeypatch); m.e.ensure(); assert m.e.close_if_idle(now=True) and m.studio == []


def test_tasklist_reading(monkeypatch):
    out = '"LM Studio.exe","5","Console","1","1,23,456 K"\n"lms.exe","6","Console","1","9,000 K"\n"chrome.exe","7","Console","1","50,000 K"\n'
    monkeypatch.setattr(E.sys, "platform", "win32"); monkeypatch.setattr(E, "run", lambda a, t: (0, out))
    assert [(n, p, round(mb)) for n, p, mb in E.studio_tasks()] == [("LM Studio.exe", 5, 121)]


@pytest.mark.parametrize("path,body,want", [
    ("/api/v1/models", {"models": [{"key": "qwen3.5-4b", "loaded_instances": [{"id": "qwen3.5-4b"}]}]}, "ready"),
    ("/api/v1/models", {"models": [{"key": "qwen3.5-4b", "loaded_instances": []}, {"key": "other", "loaded_instances": [{"id": "other"}]}]}, "empty"),
    ("/api/v0/models", {"data": [{"id": "qwen3.5-4b", "state": "loaded"}]}, "ready"),
    ("/api/v0/models", {"data": [{"id": "qwen3.5-4b", "state": "not-loaded"}]}, "empty"),
    ("/v1/models", {"data": []}, "empty")])
def test_state_from_real_shaped_answers(path, body, want):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self):
            ok = self.path == path; raw = json.dumps(body if ok else {"error": "x"}).encode()
            self.send_response(200 if ok else 404); self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)
    s = ThreadingHTTPServer(("127.0.0.1", 0), H); threading.Thread(target=s.serve_forever, daemon=True).start()
    e = Engine(Config(brains=()), BrainConfig("t", f"http://127.0.0.1:{s.server_port}/v1", "qwen3.5-4b"))
    assert e.state() == want
    s.shutdown(); s.server_close(); assert e.state() == "off"


def test_run_does_not_wait_for_a_process_left_behind():
    code = "import subprocess,sys;subprocess.Popen([sys.executable,'-c','import time;time.sleep(8)']);print('hi')"
    t = time.time(); c, out = E.run([sys.executable, "-c", code], 6)
    assert c == 0 and "hi" in out and time.time() - t < 5


def test_stop_request(monkeypatch, tmp_path):
    monkeypatch.setattr(cli.cfgmod, "ROOT", tmp_path); (tmp_path / "data").mkdir()
    lock = cli.only_one(47998); ev = threading.Event()
    def stop(): ev.set(); lock.close()
    (tmp_path / "data" / "stop").touch()          # left over from before: must not stop a new start
    cli.watch_for_stop(stop, 0.1); time.sleep(0.3); assert not ev.is_set()
    assert cli.ask_to_stop(47998, 10) == "Mira has stopped." and ev.is_set()
    assert cli.ask_to_stop(47998) == "Mira isn't running."
    again = cli.only_one(47998); assert again; again.close()


def test_heavy_libraries_stay_out_of_the_background():
    code = "import sys, mira.cli; print([m for m in ('openai','pandas','numpy','yfinance','dateparser','apscheduler','pytest') if m in sys.modules])"
    assert subprocess.run([sys.executable, "-c", code], capture_output=True, text=True).stdout.strip() == "[]"


@pytest.mark.parametrize("text,want", [
    ("15 jan", date(2027, 1, 15)), ("jan 15th", date(2027, 1, 15)), ("15th of march 2028", date(2028, 3, 15)),
    ("24 dec", date(2026, 12, 24)), ("29 feb", date(2028, 2, 29)), ("31 feb", None), ("15/1", date(2027, 1, 15)),
    ("1st august", date(2027, 8, 1)), ("sept 3rd", date(2027, 9, 3)), ("5/13", None), ("may 2", date(2027, 5, 2))])
def test_calendar(text, want):
    assert _calendar(text, date(2026, 12, 24)) == want


def test_works_seconds_after_boot(monkeypatch):
    m = LMS(monkeypatch, "empty"); monkeypatch.setattr(E.time, "monotonic", lambda: 5.0)
    m.e.ensure(); assert m.cmds[-1][0] == "load"
    m.e.sleep(); m.e.ensure(); assert m.state == "ready"

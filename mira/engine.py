"""Loads the model only when it is needed, and only if there is room for it.

LM Studio unloads it again by itself after `idle_minutes` without use (lms load --ttl). If Mira opened
LM Studio, she then closes it too. The server only ever starts on 127.0.0.1, and only her own model is unloaded.
"""
import csv
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from .brain import _direct, NotReady

log = logging.getLogger("mira")
NEVER = float("-inf")   # not 0: the clock starts at boot, and she can start seconds after it
HIDDEN = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}


def run(args, timeout):
    """(exit code, output). Output goes through a file: LM Studio may stay running and hold a pipe open."""
    with tempfile.TemporaryFile() as f:
        try:
            code = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT,
                                  timeout=timeout, **HIDDEN).returncode
        except (OSError, subprocess.TimeoutExpired) as e:
            return -1, type(e).__name__
        f.seek(0)
        return code, f.read(20000).decode("utf-8", "replace")


def free_ram_mb():
    if sys.platform == "win32":
        import ctypes

        class Status(ctypes.Structure):
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
                (n, ctypes.c_ulonglong) for n in ("total", "avail", "c", "d", "e", "f", "g")]
        s = Status(length=ctypes.sizeof(Status))
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(s)):
            return s.avail // 2**20
        return None
    try:
        return int(re.search(r"MemAvailable:\s+(\d+)", Path("/proc/meminfo").read_text())[1]) // 1024
    except (OSError, TypeError):
        return None


def free_vram_mb():
    code, out = run(["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"], 15)
    m = re.match(r"\s*(\d+)", out) if code == 0 else None
    return int(m[1]) if m else None


def tasks():
    """[(name, pid, MB)] of running programs on Windows, else []."""
    if sys.platform != "win32":
        return []
    code, out = run(["tasklist", "/FO", "CSV", "/NH"], 20)
    rows = csv.reader(out.splitlines()) if code == 0 else []
    return [(r[0], int(r[1]), int(re.sub(r"\D", "", r[4]) or 0) / 1024) for r in rows if len(r) >= 5 and r[1].isdigit()]


def studio_tasks():
    """LM Studio's own processes. lms.exe is only the short-lived command and doesn't count."""
    return [t for t in tasks() if t[0].lower().startswith(("lm studio", "llmster"))]


def processes_mb():
    """(Mira, LM Studio) memory in MB, or None where unknown."""
    if sys.platform != "win32":
        try:
            return int(re.search(r"VmRSS:\s+(\d+)", Path("/proc/self/status").read_text())[1]) // 1024, None
        except (OSError, TypeError):
            return None, None
    # A venv's python.exe is a small launcher, so Mira can be two processes.
    own = {os.getpid(), os.getppid()}
    return (round(sum(mb for name, pid, mb in tasks() if pid in own and name.lower().startswith("python"))),
            round(sum(t[2] for t in studio_tasks())))


def has_open_window(pids):
    """True if any of these processes shows a window, or if that can't be found out."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes
        user32, found = ctypes.windll.user32, []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def each(hwnd, _):
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
            if pid.value in pids and user32.IsWindowVisible(wintypes.HWND(hwnd)):
                found.append(hwnd)
            return True
        user32.EnumWindows(each, 0)
        return bool(found)
    except Exception as e:
        log.warning("Couldn't check for an LM Studio window: %s", e)
        return True


class Engine:
    def __init__(self, cfg, brain_cfg):
        self.cfg, self.model = cfg, brain_cfg.model
        parts = urlsplit(brain_cfg.base_url)
        self.port, self.root = parts.port or 80, f"http://127.0.0.1:{parts.port or 80}"
        self.lock = threading.Lock()
        self.checked = NEVER
        self.used = time.monotonic()
        self.started = False           # did she open LM Studio herself?
        self.on_wake = lambda: None    # called just before a slow load

    # --- state ---------------------------------------------------------------
    def _get(self, path):
        try:
            with _direct.open(self.root + path, timeout=5) as r:
                return json.load(r)
        except (OSError, ValueError):
            return None

    def state(self):
        """'off' (no server), 'empty' (server without the model) or 'ready'."""
        info = self._get("/api/v1/models")
        if isinstance(info, dict) and isinstance(info.get("models"), list):
            for m in info["models"]:
                ids = [i.get("id") for i in m.get("loaded_instances") or []]
                if self.model in ids or ids and m.get("key") == self.model:
                    return "ready"
            return "empty"
        info = self._get("/api/v0/models")     # older LM Studio versions
        if isinstance(info, dict) and isinstance(info.get("data"), list):
            return "ready" if any(m.get("id") == self.model and m.get("state") == "loaded" for m in info["data"]) else "empty"
        return "empty" if self._get("/v1/models") else "off"

    @staticmethod
    def lms():
        home = Path.home() / ".lmstudio" / "bin" / ("lms.exe" if sys.platform == "win32" else "lms")
        path = shutil.which("lms") or (str(home) if home.is_file() else None)
        if not path:
            raise NotReady("I can't find LM Studio's lms command, so I can't load the model.")
        return path

    def _room(self):
        vram, ram = free_vram_mb(), free_ram_mb()
        if vram is not None and vram < self.cfg.min_free_vram_mb:
            return f"{vram / 1024:.1f} GB of graphics memory is free and I need about {self.cfg.min_free_vram_mb / 1024:.1f}"
        if ram is not None and ram < self.cfg.min_free_ram_mb:
            return f"{ram / 1024:.1f} GB of memory is free and I need about {self.cfg.min_free_ram_mb / 1024:.1f}"
        return ""

    # --- actions -----------------------------------------------------------------
    def ensure(self, wake=True):
        """Returns when the model is ready, or raises NotReady with a reason he can read."""
        idle = self.cfg.idle_minutes * 60
        self.used = time.monotonic()
        if time.monotonic() - self.checked < min(idle / 2, 60):
            return
        with self.lock:
            state = self.state()
            if state == "ready":
                self.checked = time.monotonic()
                return
            if not wake:
                raise NotReady("The model is asleep.")
            short = self._room()
            if short:
                raise NotReady(f"I can't load my model right now: {short}. Close something heavy and try again. "
                               "Reminders and slash commands still work.")
            lms = self.lms()
            try:
                self.on_wake()
            except Exception as e:     # only a courtesy message
                log.warning("Couldn't say I'm waking up: %s", e)
            if state == "off":
                self.started = not studio_tasks()
                run([lms, "server", "start", "--bind", "127.0.0.1", "-p", str(self.port)], 90)
                end = time.monotonic() + 60
                while (state := self.state()) == "off":
                    if time.monotonic() > end:
                        raise NotReady("LM Studio's server didn't start. Open LM Studio once on the laptop and try again.")
                    time.sleep(1)
            if state != "ready":
                code, out = run([lms, "load", self.model, "--gpu", "max", "-c", str(self.cfg.context_tokens),
                                 "--ttl", str(idle), "--identifier", self.model, "-y"], 180)
                if code != 0 or self.state() != "ready":
                    log.warning("Model load failed (%s): %s", code, " ".join(out.split())[-300:])
                    raise NotReady("LM Studio couldn't load the model. The reason is in data/mira.log.")
            self.checked = time.monotonic()

    def sleep(self):
        """/sleep: unloads the model and closes LM Studio completely."""
        with self.lock:
            self.checked = NEVER
            if self.state() == "off" and not studio_tasks():
                return "I'm already asleep, and LM Studio is closed."
            return self._close()

    def close_if_idle(self, now=False):
        """Closes the LM Studio she started herself, once unused, unless he has its window open."""
        if not self.started or not self.cfg.close_lmstudio:
            return False
        if not now and time.monotonic() - self.used < self.cfg.idle_minutes * 60 + 30:
            return False
        with self.lock:
            if has_open_window({t[1] for t in studio_tasks()}):
                self.started = False      # he's using it now, so it's his to close
                return False
            self.checked = NEVER
            log.info(self._close())
            return True

    def _others(self):
        """Models that someone else loaded."""
        info = self._get("/api/v1/models")
        if not isinstance(info, dict):
            return []
        return [i["id"] for m in info.get("models") or [] for i in m.get("loaded_instances") or []
                if i.get("id") and i["id"] != self.model and m.get("key") != self.model]

    def _close(self):
        self.started = False
        if self.state() == "ready":
            run([self.lms(), "unload", self.model], 60)
        others = self._others()
        if others:
            return f"My model is unloaded. I left LM Studio open because another model is loaded: {', '.join(others)}."
        before = studio_tasks()
        if self.state() != "off":
            run([self.lms(), "server", "stop"], 30)
        names = {t[0] for t in before}
        if any(n.lower().startswith("llmster") for n in names):
            run([self.lms(), "daemon", "down"], 30)
        for force in ([], ["/F", "/T"]):   # ask first; in the background it usually only hides, so then insist
            left = {t[0] for t in studio_tasks()}
            if not left:
                break
            for name in left:
                run(["taskkill", *force, "/IM", name], 20)
            for _ in range(5):
                if not studio_tasks():
                    break
                time.sleep(1)
        if studio_tasks():
            return "The model is unloaded, but LM Studio didn't close."
        freed = round(sum(t[2] for t in before))
        return "Model unloaded and LM Studio closed." + (f" That freed about {freed} MB of memory." if freed else "")

    def status(self):
        words = {"off": "LM Studio's server is off", "empty": "asleep (not loaded)", "ready": "awake (loaded)"}
        vram, ram = free_vram_mb(), free_ram_mb()
        mine, studio = processes_mb()
        gb = lambda mb: "unknown" if mb is None else f"{mb / 1024:.1f} GB"
        return "\n".join(filter(None, [
            f"Model: {words[self.state()]}",
            f"Free graphics memory: {gb(vram)}", f"Free memory: {gb(ram)}",
            f"I'm using {mine} MB" if mine else "",
            f"LM Studio is using {studio} MB" if studio else "",
            f"The model unloads after {self.cfg.idle_minutes} idle minutes" + (", and LM Studio closes if I opened it."
                                                                               if self.cfg.close_lmstudio else ".")]))


class ManagedBrain:
    """Wakes the model before a request. The background step may use it but never wakes it."""

    def __init__(self, brain, engine):
        self.brain, self.engine, self.name = brain, engine, brain.name

    def chat(self, messages, **kw):
        self.engine.ensure(wake=threading.current_thread().name != "mira-background")
        try:
            return self.brain.chat(messages, **kw)
        except Exception:
            self.engine.checked = NEVER    # look again next time
            raise

    def models(self):
        return self.brain.models()

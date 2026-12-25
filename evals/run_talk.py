"""Whole conversations through the REAL model, in a throwaway database. Nothing is sent, searched or saved.

    python evals/run_talk.py

SEEN: Darren's own conversations of 24-25 December that went wrong; the code was fixed on these.
FRESH: written by Claude before the first run. Once read, they are seen too.
Each step: message, a pattern the reply must match, a pattern it must not match. The patterns are rough, so read the
replies as well: evals/results/talk.txt. Chat replies use temperature 0.6 and can differ between runs.
"""
import re
import sys
import tempfile
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from mira.brain import BrainPool, LMStudioBrain
from mira.cli import Terminal
from mira.clock import FixedClock
from mira.config import load_config
from mira.db import Database
from mira.engine import Engine, ManagedBrain

EVE, XMAS = "2026-12-24T22:15:00", "2026-12-25T12:20:00"
WA, NOT_DONE = r"WhatsApp for", r"(?i)can't (?:actually )?(?:send|transmit|open)|copy and paste"
SEEN = {
    "christmas wish": (XMAS, [
        ("Culd u draft me a message to send as a beautiful wish for Christmas wishing him and his family ??", WA, r"Subject:"),
        ("Nah be more creative with ur message", WA, r"(?i)be more creative"),
        ("Culd u generate another version of it??", WA, None),
        ("Well a bit shorter", WA, None),
        ("jus replace the last 2 words with and lots of cake", r"lots of cake", None),
        ("This is good love", None, WA),
        ("Yes let's send it", WA + r"(?s:.)*wa\.me", NOT_DONE),
        ("Send that to darren", r"WhatsApp for Darren Dsouza", NOT_DONE)]),
    "calendar": (EVE, [
        ("Well wts tomorrow ??", r"Christmas", None), ("Is there any festival tomorrow??", r"Christmas", None),
        ("When's the new year ?", r"8 days", r"(?i)two days")]),
    "small mistakes": (EVE, [
        ("U said u can send mails right??", None, r"Subject:"), ("Ok I'll do it myself", None, r"No reminders"),
        ("Can u message ppl on WhatsApp??", r"(?i)yes|button|tap|can", r"not sent")]),
    "new morning": (XMAS, [("Hello mira", None, r"(?i)christmas eve|good ?night")]),
}
FRESH = {
    "running late": (XMAS, [
        ("cn u write a msg for rohan tht il be 20 mins late", r"WhatsApp for Rohan", None),
        ("make it sound a bit sorry", WA, None),
        ("nah too much, tone it down", WA, None),
        ("ok perfect", None, WA),
        ("alright shoot it across to him", WA, NOT_DONE)]),
    "leave note": (XMAS, [
        ("need a text for my manager saying im on leave tmrw cos im unwell", WA, r"Subject:"),
        ("dont mention im unwell", WA, r"(?i)unwell.*wa\.me"),
        ("can it be more professional", WA, None),
        ("what was the first one u wrote", None, None)]),
    "reminder twists": (XMAS, [
        ("ping me at 6 this evening abt the electricity bill", r"6:00 pm", None),
        ("actually half an hour later than that", r"6:30 pm", None),
        ("nvm bin that one", r"(?i)cancel", None)]),
    "knowledge": (XMAS, [
        ("why is the sky blue", r"(?i)scatter", r"Search the web"), ("who wrote the mahabharata", r"(?i)vyasa", None),
        ("whats the capital of australia", r"(?i)canberra", None), ("what does PE ratio mean", r"(?i)earnings", None),
        ("how many legs does a spider have", r"(?i)eight|8", None),
        ("and an ant ?", r"(?i)six|6", None),
        ("whos the prime minister of japan rn", r"(?i)search|web", None)]),
    "follow the thread": (XMAS, [
        ("im thinking of going to coorg or gokarna next month", None, r"Search the web"),
        ("which one has beaches", r"(?i)gokarna", None),
        ("and the other one, whats it known for", r"(?i)coffee|hill|coorg", None),
        ("which two places did i just mention", r"(?is)(?=.*coorg)(?=.*gokarna)", None)]),
}


def quote(symbol):
    return {"price": 100.0, "previous": 99.0, "date": date(2026, 12, 24)}


def run(name, at, steps, cfg, brain, log):
    good = 0
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        db, out = Database(Path(d) / "t.db"), []
        t = Terminal(cfg, db, FixedClock(at), brain, out.append, quote=quote, search=lambda q: [])
        t.handle("/contact add Darren Dsouza 9876543210")
        for msg, want, never in steps:
            out.clear()
            t.handle(msg)
            t.a.clock.advance(seconds=40)
            reply = "\n".join(map(str, out))
            ok = (not want or re.search(want, reply)) and not (never and re.search(never, reply))
            good += bool(ok)
            log(f"{'ok  ' if ok else 'FAIL'} [{name}] {msg}\n       " + reply.replace("\n", "\n       "))
        db.close()
    return good


def main():
    cfg = load_config()
    brain = LMStudioBrain(cfg.brains[0])
    brain = BrainPool([ManagedBrain(brain, Engine(cfg, cfg.brains[0])) if cfg.manage_model else brain])
    (HERE / "results").mkdir(exist_ok=True)
    for stream in (sys.stdout,):
        stream.reconfigure(encoding="utf-8", errors="replace")
    totals = []
    with open(HERE / "results" / "talk.txt", "w", encoding="utf-8") as f:
        def log(x):
            print(x)
            f.write(x + "\n")
        for label, talks in (("SEEN", SEEN), ("FRESH", FRESH)):
            log(f"\n######## {label}")
            good = sum(run(n, at, steps, cfg, brain, log) for n, (at, steps) in talks.items())
            totals.append(f"{label}: {good}/{sum(len(s) for _, s in talks.values())}")
        log("\n" + "   ".join(totals) + "   (rough patterns: read the replies too)")


if __name__ == "__main__":
    main()

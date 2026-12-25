"""Runs the test messages through the REAL model. Nothing is saved, searched, priced or sent.

    python evals/run_evals.py            all sets
    python evals/run_evals.py fresh      only the unseen ones (or: seen)

FRESH: planner_new4, written before the WhatsApp tool was added to the planner prompt.
"trap" cases are ordinary chat that must NOT change or cancel anything.
SEEN: planner_new, 2 and 3, memory_new, 2 and 3, and the Round 6 messages. Already used to fix things, so they only show
whether something broke. Once fresh results have been read, that set is seen too.
Temperature 0, pinned clock, one run. With 26-42 cases, one case is 2-4 points.
"""
import csv
import json
import statistics
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
from mira.brain import BrainError, BrainPool, LMStudioBrain
from mira.engine import Engine, ManagedBrain
from mira.clock import FixedClock
from mira.config import load_config
from mira.db import Database
from mira.memory import Memory
from mira.planner import check, propose
from mira.text import drop_quotes, expand, looks_pasted
from mira.timeparse import Exact, parse_when
import replay

OUT = HERE / "results"


def read(name):
    """Hinglish cases are kept on file but skipped: Mira is English-only since 24 Dec 2026."""
    rows = [json.loads(x) for x in open(HERE / name, encoding="utf-8") if x.strip()]
    return [r for r in rows if r.get("lang") != "hinglish"]


def matches(tasks, want):
    return [t[0] for t in tasks] == [w[0] for w in want] and all(
        all(word.lower() in json.dumps(t[1], ensure_ascii=False).lower()
            or word == "hour" and t[1].get("minutes") == 60 for word in w[1:])
        for t, w in zip(tasks, want))


def report(name, rows, keys):
    OUT.mkdir(exist_ok=True)
    with open(OUT / f"{name}.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, rows[0].keys())
        w.writeheader()
        w.writerows(rows)
    print(f"\n== {name}: {len(rows)} cases, median {statistics.median(r['seconds'] for r in rows):.2f} s")
    for k, label in keys:
        print(f"  {label}: {sum(r[k] for r in rows)}/{len(rows)}")
    main = keys[-1][0]
    if "asks_first" in rows[0]:
        print(f"  asks before acting: {sum(r['asks_first'] for r in rows)}")
    for cat in dict.fromkeys(r["cat"] for r in rows):
        sub = [r for r in rows if r["cat"] == cat]
        print(f"    {cat}: {sum(r[main] for r in sub)}/{len(sub)}")
    for r in rows:
        if not r[main]:
            print(f"  FAIL [{r['cat']}] {r['msg'][:100]!r}\n    want {r['want']}\n    got  {r['got']}\n    raw  {r['raw'][:400]}")


def planner(brain, cases, clock, name):
    rows, now = [], clock.now()
    for c in cases:
        hist = [{"role": r, "content": t} for r, t in c.get("hist", [])]
        last = tool = None
        hint = ""
        if c.get("last"):
            text, when = c["last"]
            due = parse_when(when, now)
            assert isinstance(due, Exact), c
            last = {"text": text, "due": due.when}
            tool = {"tool": "add_reminder", "args": {"text": text, "when": when}}
            hint = f"LAST: reminder '{text}' {when}"
        elif c["cat"] in ("quote", "search") and hist:
            t = "get_quote" if c["cat"] == "quote" else "web_search"
            tool = {"tool": t, "args": {}}
        ctx = c.get("ctx") or dict(last_reminder=last, last_tool=tool, open_reminders=[last["text"]] if last else [])
        t0, raw, err = time.perf_counter(), [], ""
        try:
            raw = [] if looks_pasted(c["msg"]) else propose(brain, expand(c["msg"]), now, hist, hint)
        except BrainError as e:
            err = str(e)
        secs = time.perf_counter() - t0
        plan = check(raw, c["msg"], now, history=hist, **ctx)
        alone = [(t.get("tool"), t.get("args")) for t in raw if isinstance(t, dict)]
        got = [(t.tool, t.args) for t in plan.tasks]
        rows.append({"cat": c["cat"], "msg": c["msg"], "want": c["want"], "got": got,
                     "asks_first": any(t.offer for t in plan.tasks), "told": plan.messages,
                     "dropped": plan.dropped, "raw": json.dumps(raw, ensure_ascii=False) + err,
                     "model_alone": matches(alone, c["want"]), "with_guards": matches(got, c["want"]),
                     "seconds": round(secs, 2)})
    report(name, rows, [("model_alone", "model alone"), ("with_guards", "with guards")])


def seen():
    out = []
    for c in read("seen_outputs.jsonl"):
        if c["set"] != "round6" or c["id"] in replay.IN_CODE:
            continue
        want = [[t] for t in replay.NOW_WANT.get(c["id"], c["tools"])]
        if c["cat"] == "cancel" and "cancel" in c["msg"] or "don't remind me about the gym" in c["msg"]:
            want = [["cancel_reminder"]]     # a cancel tool exists now
        for i, m in c["must"]:
            if want and want[0][0] == c["tools"][i] and not m.endswith(".ns"):
                want[i].append(m)
        out.append({"cat": c["cat"], "msg": c["msg"], "hist": c["hist"], "want": want,
                    "ctx": replay.CTX.get(c["id"], {})})
    return out


def memory(brain, cases, clock, name):
    rows = []
    for c in cases:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            db = Database(Path(d) / "m.db")
            m = Memory(db, clock, brain)
            for k in c.get("known", []):
                m.save(k, "personal")
                clock.advance(seconds=1)
            before = {f["id"] for f in m.all()}
            t0, raw = time.perf_counter(), []
            try:
                raw = [] if looks_pasted(c["msg"]) else m.suggest(drop_quotes(c["msg"]))[0]
                saved = m.learn(c["msg"])   # temperature 0: same suggestions, now through the checks
            except BrainError as e:
                saved = [f"error: {e}"]
            secs = (time.perf_counter() - t0) / 2
            new = [f["content"] for f in m.all() if f["id"] not in before]
            gone = len(before - {f["id"] for f in m.all()})
            ok = len(new) == len(c["want"]) and all(any(w in n.lower() for n in new) for w in c["want"]) \
                and gone == (1 if c.get("replaces") else 0) and not any(s.startswith("error") for s in saved)
            alone = [str(f.get("content", "")) for f in raw]
            rows.append({"cat": c["cat"], "msg": c["msg"], "want": c["want"], "got": new,
                         "raw": json.dumps(raw, ensure_ascii=False),
                         "model_alone": len(alone) == len(c["want"]) and
                         all(any(w in n.lower() for n in alone) for w in c["want"]),
                         "with_checks": ok, "seconds": round(secs, 2)})
            db.close()
    report(name, rows, [("model_alone", "model alone"), ("with_checks", "with checks")])


def main():
    which = sys.argv[1:] or ["fresh", "seen"]
    if set(which) - {"fresh", "seen"}:
        raise SystemExit("Use: fresh, seen, or nothing for both")
    cfg = load_config()
    brain = LMStudioBrain(cfg.brains[0])
    brain = BrainPool([ManagedBrain(brain, Engine(cfg, cfg.brains[0])) if cfg.manage_model else brain])
    today = "2026-12-24T11:00:00"
    if "fresh" in which:
        print("\n######## FRESH")
        planner(brain, read("planner_new4.jsonl"), FixedClock(today), "planner_new4")
    if "seen" in which:
        print("\n######## SEEN (regression check only)")
        planner(brain, read("planner_new.jsonl"), FixedClock(today), "planner_new")
        planner(brain, read("planner_new2.jsonl"), FixedClock(today), "planner_new2")
        planner(brain, read("planner_new3.jsonl"), FixedClock(today), "planner_new3")
        planner(brain, seen(), FixedClock("2026-12-03T10:00:00"), "planner_seen_round6")
        memory(brain, read("memory_new.jsonl"), FixedClock(today), "memory_new")
        memory(brain, read("memory_new2.jsonl"), FixedClock(today), "memory_new2")
        memory(brain, read("memory_new3.jsonl"), FixedClock(today), "memory_new3")
    print(f"\nFull results: {OUT}")


if __name__ == "__main__":
    main()

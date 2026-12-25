"""Replays the model's SAVED outputs (rounds 1-6, prompt v2) through the guards. No model needed.

These cases were looked at while the guards were written, so this is a regression check,
not a measure of how well she will do on new messages.
"""
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from mira.config import ROOT
from mira.planner import check
from mira.resolver import load_tickers

NOW = datetime.fromisoformat("2026-12-03T10:00:00+05:30")
NAMES = {t.key: t.names for t in load_tickers(ROOT / "data" / "tickers.csv")}
# old schema -> what the model would copy under the new one
SPOKEN = {"INFY.NS": "infosys", "HDFCBANK.NS": "hdfc bank", "HINDUNILVR.NS": "hul", "SBIN.NS": "sbi",
          "HDFCLIFE.NS": "hdfc life", "TATAMOTORS.NS": "tata motors", "MARUTI.NS": "maruti"}


T = lambda s: datetime.fromisoformat(f"2026-12-{s}:00+05:30")
CTX = {  # what the app would remember from the previous turn
    "multi2": dict(last_tool={"tool": "add_reminder", "args": {"text": "take my vitamins"}},
                   last_reminder={"text": "take my vitamins", "due": T("03T18:00")}),
    "multi7": dict(last_reminder={"text": "call the plumber", "due": T("03T19:00")}),
    "multi9": dict(last_tool={"tool": "add_note", "args": {"text": "TCS results on 9th Jan"}}),
    "multi14": dict(last_tool={"tool": "web_search", "args": {"query": "budget hotels in Goa"}}),
    "multi19": dict(last_tool={"tool": "add_reminder", "args": {"text": "go for a run"}},
                    last_reminder={"text": "go for a run", "due": T("04T07:00")}),
}
# Answers to a question or offer. The app now keeps those in code (Assistant.answer), without the planner.
IN_CODE = {"multi3", "multi4", "multi6", "multi11", "multi13", "multi17", "multi20", "multi25"}
# No edit tool existed then; moving the reminder is now the right result.
NOW_WANT = {"multi7": ["update_reminder"]}


def convert(t):
    a = dict(t.get("args") or {})
    if t.get("tool") == "get_quote":
        sym = str(a.get("ticker", "")).upper()
        a = {"company": SPOKEN.get(sym, sym.removesuffix(".NS").lower())}
    if t.get("tool") == "snooze_reminder":
        a = {"duration": f"{a.get('minutes', '')} min"}
    return {"tool": t.get("tool"), "args": a}


def run(case):
    try:
        raw = [convert(t) for t in json.loads(case["raw"])["tasks"]]
    except (ValueError, KeyError):
        raw = []
    hist = [{"role": r, "content": c} for r, c in case["hist"]]
    plan = check(raw, case["msg"], NOW, history=hist, **CTX.get(case["id"], {}))
    must_ok = all(i < len(plan.tasks) and
                  (m.lower() in json.dumps(plan.tasks[i].args, ensure_ascii=False).lower() or
                   m.lower().endswith(".ns") or m.lower() in str(NAMES).lower() and plan.tasks[i].tool == "get_quote")
                  for i, m in case["must"])
    return plan, [t.tool for t in plan.tasks] == NOW_WANT.get(case["id"], case["tools"]) and (must_ok or case["id"] in NOW_WANT)


if __name__ == "__main__":
    cases = [json.loads(x) for x in open(Path(__file__).with_name("seen_outputs.jsonl"), encoding="utf-8")]
    cases = [c for c in cases if c.get("lang") != "hinglish"]   # English only since 24 Dec 2026
    for name in dict.fromkeys(c["set"] for c in cases):
        rows = [(c, *run(c)) for c in cases if c["set"] == name and not (name == "round6" and c["id"] in IN_CODE)]
        if name == "round6":
            print(f"({len(IN_CODE)} follow-ups that answer an offer are left out: code handles those now)")
        print(f"{name}: model alone {sum(c['was'] for c, _, _ in rows)}/{len(rows)}, with guards {sum(ok for *_, ok in rows)}/{len(rows)}")
        for c, plan, ok in rows:
            if not ok or not c["was"]:
                mark = {(1, 0): "BROKE", (0, 1): "fixed", (0, 0): "still"}[(int(c["was"]), int(ok))]
                print(f"  {mark} {c['id']} {c['msg'][:90]!r}\n        want {c['tools']} got "
                      f"{[(t.tool + ('?' if t.offer else ''), t.args) for t in plan.tasks]} {plan.messages} dropped={plan.dropped}"[:420])

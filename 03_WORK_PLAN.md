# Mira: Work Plan
Drafted 2026-12-24. Status: B1-B4 BUILT 2026-12-24 (150 unit tests pass with a fake model, on Python 3.11 and 3.13 on Linux). Not yet run on Windows or against the real model: that is session S1. Turns section L of 02_DESIGN_AND_ROADMAP.md into build batches (Claude) and sessions (Darren). Task numbers (#) are the ones in section L.

## 1. How the work splits
- Claude can build and unit-test without the PC: anything that is plain Python. A fake brain with scripted replies stands in for the model.
- Needs Darren's PC: anything that measures the real model (chat feel, planner accuracy, extractor quality), run by Claude Code or in a session with the folder connected.
- Needs Darren himself: accounts, tokens, test phrasings, ratings, decisions.
- Unit tests passing here shows the code logic works. It says nothing about how well the 4B model behaves.

## 2. Build batches (Claude)
| Batch | Contents | Tasks | Needs first | Done when |
|---|---|---|---|---|
| B1 Foundation | Project skeleton, config (127.0.0.1 only), SQLite schema, brain interface (ordered list of OpenAI-compatible URLs), fake brain, terminal chat, saved history | #9, #1, part of #2 | Go-ahead | Tests pass with fake brain; config rejects `localhost` |
| B2 Reminders engine | Time parsing with pinned clock, am/pm ambiguity, scheduler, overdue-on-startup, snooze, cancel, undo | #7 | B1 | Due, overdue, restart and ambiguous-time tests pass |
| B3 Context + summary | Token-budgeted prompt builder, ~80% trigger, `/new`, language tag | #4, rest of #2, code side of #21 | B1 | Never drops persona or current message; stays in budget |
| B4 Resolver + action log | Fuzzy match for tickers, contacts, reminders, notes; candidate lists; last-action pointer for "make it 8" | part of #6 | B2 | Ambiguous input always returns options, never a silent guess |
| B5 Memory | Facts table, extractor call, `/memory` list/edit/delete, category retrieval | #3 | B3 | Updates supersede old facts; extractor receives only Darren's messages |
| B6 Planner + tools | Forced JSON, step loop (cap 5), guards, notes, quotes, search, confirmations | #5, #6 | B2, B4, planner prompt v2 + schema, session S2 cases | At least ~85% fully correct on the new unseen set |
| B7 Telegram | User-ID lock, Done/Snooze/Undo/option buttons | #8 | B6, bot token | Reminder fires on time after a restart; other user IDs ignored |
| B8 Hosting | VM service, authenticated brain API, Tailscale, failover, queue, backup, switchover checklist | #10-13 | B7, one-week soak | Laptop off: reminders still fire and messages queue with a notice |
| B9 Extras | Injection test set FIRST, then Gmail triage; calendar + drafts; finance digest | #16, #15, #17, #18 | B8 for always-on digests | Injection set passes before real mail is connected |

B1-B4 were built in one run without the PC or the model. Build notes:
- The reminders table is the only record of what is due; APScheduler just checks it every 10 s. This replaces the "persistent job store" in the design, which would have kept a second copy.
- Time parsing is our own strict parser; dateparser handles only calendar dates such as "15 jan". Any word it doesn't understand makes it ask.
- "Make it 8" keeps the reminder's own am/pm (7 pm becomes 8 pm), shown in the reply with Undo.
- TATAMOTORS no longer exists on NSE. "Tata Motors" now offers TMPV or TMCV.
- Name-matching thresholds and most ticker symbols are unverified.

## 3. Sessions to schedule (Darren)
Times are rough guesses, not measurements.
| Session | What | Time | After |
|---|---|---|---|
| S0 | Paste Round 6 results, confirm old models deleted, make the section 5 decisions, connect the project folder | 1 h | now |
| S1 | Run B1-B4 on the laptop; 10-minute real chat; note anything off | 1 h | B4 |
| S2 | Write ~40 planner test messages with expected outcomes, BEFORE B6 prompt work: varied notes, snoozes, follow-ups, Hinglish, typos | 1.5 h | any time before B6 |
| S3 | Test memory: tell her facts, change them, check `/memory` | 1 h | B5 |
| S4 | Run the planner evaluation; review failures one by one | 1.5 h | B6 |
| S5 | Create the bot with BotFather, set token locally, test buttons and restart | 1 h | B7 |
| Soak | Use her daily for a week, log mistakes | 10 min/day | S5 |
| S6 | Google Cloud signup, verify free-tier terms, budget alert, VM setup | 2 h | soak |
| S7 | Tailscale, authenticated API, laptop-off test | 1.5 h | S6 |
| S8 | Backup restore test, Oracle standby drill | 1 h | S7 |
| Any time | Rate voice replies (#19) | 30 min | - |
| When repaired | Acer specs and benchmark (#14) | 1 h | - |

S0-S5 is about 7 hours. At two sessions a week: MVP in about 3 weeks, then a one-week soak, then hosting in about 1.5 weeks. "Weekend MVP" is possible only if nearly all of S0-S5 fits in one weekend with few planner failures.

## 4. Risks
- The planner scores (88-92%) were measured on 7 tools. The design chat added cancel_reminder, search_notes and update_reminder, so those scores do not carry over. Hence S2 and a fresh evaluation.
- Follow-ups ("make it 8 instead") are the likeliest weak spot for a 4B model.
- With ~40 cases one case is 2.5 points; treat +/-1 case as noise.
- The NSE company list source and its terms are unverified; check before relying on it in B4/B6. B4 can use a small hand-made table until then.
- Free-tier terms can change; verify at signup.

## 5. Decisions needed
Decided 2026-12-24:
1. Confirm rule: local writes run at once with Undo; confirmation stays for sending, deleting, and anything leaving the machine. The brief (section 6) still says confirm every side effect and needs updating.
2. `update_reminder(ref, when)` is in.

Still open:
3. Queued messages (before B8): the brief says the cloud holds only reminder text and the bot token, but queueing messages while the laptop is off puts chat text on the VM. Proposal: keep queued text only until delivered, then delete it. Alternative: tell Darren to resend, store nothing.

Not blocking yet: affection level (before final persona), calendar source (before #17), API fallback (default no).

# Mira, batches B1-B7 + background mode

Terminal and Telegram. Python 3.11 or newer. PowerShell, inside this folder:

    .venv\Scripts\python -m pip install -r requirements.txt
    .venv\Scripts\python -m pytest -q          # expect 351 passed
    .venv\Scripts\python -m mira --check
    .venv\Scripts\python -m mira
    .venv\Scripts\python evals\run_evals.py    # scores the real model, saves nothing

New install: create `.venv` first (`py -m venv .venv`) and copy config.example.toml to config.toml.

## Turn on web search (once)
1. Make a free account at tavily.com and copy your API key. The free plan needs no card.
2. Copy secrets.example.toml to secrets.toml and paste the key between the quotes.
Never put the key in a chat. `python -m mira --check` says whether it was found.

## Telegram (once)
1. In Telegram, message @BotFather, send /newbot, and follow it. Copy the token it gives you.
2. Put it in secrets.toml as telegram_bot_token.
3. Run `.venv\Scripts\python -m mira --telegram-setup`, message your bot, and copy the telegram_user_id
   line it prints into secrets.toml.
4. From then on: `.venv\Scripts\python -m mira --telegram`

The laptop must be on and awake. While it's off, nothing fires and she can't answer. Reminders you
missed arrive at the next start. Messages you sent meanwhile are never carried out late; she asks you to resend.
Only your user ID is answered. Run either the terminal or Telegram, not both at once.
If the token ever leaks, send /revoke to @BotFather.

## Background mode
    .venv\Scripts\python -m mira --autostart on       # start hidden whenever you log in to Windows
    .venv\Scripts\pythonw start_mira.pyw              # start hidden right now
    .venv\Scripts\python -m mira --stop               # stop the hidden one (can take up to a minute)
    .venv\Scripts\python -m mira --autostart off

- By herself she uses about 35 MB (measured on Linux; /status shows it on this PC).
- The model loads when a message needs it, and LM Studio unloads it after idle_minutes (15) without use.
- If less than min_free_vram_mb or min_free_ram_mb is free, she says so instead of loading.
- `/sleep` unloads the model and closes LM Studio completely, whoever opened it.
- After idling, or when she stops, she closes LM Studio only if she opened it and its window isn't showing
  (close_lmstudio in config.toml).
- She never closes it while a model that isn't hers is loaded.
- `/status`, `/wake` and `/sleep` work from Telegram and the terminal.
- Problems are written to data/mira.log. It never holds your token, and holds no chat text on purpose.
- To turn all this off, set manage_model = false in config.toml.

## Drafts, dates and general knowledge
- The newest message draft stays "open" for 30 minutes. "Shorter", "another version", "replace the last 4 words with ..."
  and "send it to Priya" all act on it. She still can't send: a button opens WhatsApp and you press send.
- Plain date and festival questions are answered by code. Festivals that move each year are in data/festivals.csv,
  filled up to December 2027; add the next year's rows when the government list is out.
- General knowledge comes from the model, so check anything important, or type "search for ...".
- `python evals\run_talk.py` plays whole conversations through the real model without saving or sending anything.

## When she gets something wrong
Send `/wrong` right after, ideally with what should have happened: `/wrong it should be 9 pm`.
It stays in data/mira.db on this laptop. `/wrong list` and `/wrong delete 1` manage it. It keeps a copy of the
message, so /clear doesn't remove it.

## Just type normally
Reminders (set, move, cancel, snooze), notes (save, find), NSE prices, web search, email drafts, chat.
`/help` lists the slash commands, which work without the model (except /new).

English only. Other languages are not understood reliably, and she always answers in English.

## What code decides, not the model
- Times, prices, IDs and tickers. Times come from your words; anything unclear is asked.
- Whether you asked at all: an action your message does not support is dropped, and an unclear edit is asked first.
- Yes / no / "the second one" answers, which never go through the planner.

## Asks first
Web searches (you see the exact words), cancelling, deleting. Reminders and notes save at once, with /undo.

## What leaves this PC
- Share prices: the ticker goes to Yahoo Finance. No confirmation.
- Web search: the confirmed words go to Tavily, under your account.
- Telegram: everything you and Mira say there passes through Telegram's servers, including /memory and /notes.
  Bot chats are not end-to-end encrypted. Use the terminal for anything you want kept on the laptop.
- WhatsApp: the message and number are in the button's link, so Telegram sees them too.
- Emails are only drafted and shown. There is no send.

## WhatsApp
Say "whatsapp Priya that I'm 10 minutes late". She writes it and shows an "Open in WhatsApp" button with the text
already typed; you press send. She has no access to your WhatsApp and can't send anything.
- Save numbers with `/contact add Priya Rao 98765 43210` (10 digits are taken as Indian; otherwise start with +).
  Without a number, WhatsApp asks which chat.
- Put words in "quotes" to use them exactly.
- "send Vivek a whatsapp at 9 pm saying..." offers a reminder at 9 pm with the button on it.

## Memory
Learned in the background from your own messages only, and announced when saved. `/memory` lists, edits, forgets.
Forgetting a fact doesn't remove it from old chat messages or the summary. `/clear` deletes those.

## Not yet
Hosting (B8), so she isn't always on, Gmail, calendar, repeating reminders, alerts such as "when X drops below Y".

## Unverified
- Telegram: tested against a stand-in server only.
- Starting LM Studio and loading the model by herself on Windows, and autostart.
- The WhatsApp button on a real phone.
- Live search through Tavily: tested against a stand-in server only.
- Accuracy after the third round of fixes: run evals\run_evals.py.
- Most symbols in data/tickers.csv against NSE's current list.

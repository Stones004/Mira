"""The draft he is working on: reading "a bit shorter", "send it" and exact word edits."""
import re

from .text import expand

QUOTED = re.compile(r"[\"“]([^\"”]{3,600})[\"”]")
LEAD = r"^\W*(?:(?:yes|yeah|yep|ok|okay|sure|well|now|so|no|nah|nope|hey|mira|great|perfect|cool|good|nice|this is good|please|just|and|then|but)\W+)*"
SEND = re.compile(
    LEAD + r"(?:let'?s|let me|let us|can you|could you|will you|you can|i(?:'ll| will)?(?: now)?(?: have| want| need|'d like)? to|go ahead and)?\s*"
    r"(?:now |just |please |to )*(?:send|share|forward|whats\s?app|mail|e-?mail|text)\s+"
    r"(?:(?:this|that|the)(?: \w+)? (?:one|message|draft|mail|email|text|version|wish)|it|this|that)\b(?P<rest>.*)$", re.I | re.S)
VIA = re.compile(r"\b(?:on|via|through|by|over|as|in|using)\s+(?:an?\s+|my\s+)?(whats\s?app|e-?mail|mail|text|message)(?:\s+message)?\b", re.I)
TO = re.compile(r"^\W*to\s+(?P<to>[\w.'@+-]+(?:\s+[\w.'-]+){0,2}?)\W*$", re.I)
# Clear instructions about wording. Anything vaguer goes to the model.
EDIT = re.compile(
    r"\b(?:formal|informal|casual|shorter|shorten|longer|polite\w*|friendl\w*|funn(?:y|ier)|warmer|simpler|sweeter|crisper|creative|poetic|"
    r"rewrite|reword|rephrase|tweak\w*|redo|regenerate|another (?:version|one|draft|try)|(?:different|new|other) version|"
    r"(?:bit|little|make it|make this|much|be|something) better|"
    r"(?:replace|change|swap|remove|delete|drop|cut) the (?:last|first|word|line|sentence|part|past|greeting|ending|emoji)\w*)\b", re.I)
SOFT = re.compile(r"\b(?:change|add|remove|mention|include|instead|replace|swap|take out|also say|tell (?:him|her|them)|make it|"
                  r"start with|end with|without the)\b", re.I)
FEELING = re.compile(r"\bI(?:'m| am|'ll be| will be| feel| was)\b|\bfeel(?:ing)? (?:a )?(?:bit |little |much )?better\b", re.I)
CLAUSE = re.compile(r"\b(?:saying|say that|says|telling|asking|about|regarding|to tell|to ask|to say|to inform|wishing|for|"
                    r"that (?:i|i'm|we|he|she|the|my|our|there))\b|\w:\s", re.I)
FILL = set("""said says send sending sent mail mails email emails e-mail message messages text texts whatsapp right able people someone
anyone ok okay well now hey mira use write writing draft drafts drafting make let let's also then need want directly through via there any how something
him her them one yeah yes sure don't can't know new another again out up like get prepare on""".split())
SELF = re.compile(r"\bto (?:me+|myself|my ?self)\b", re.I)


def quote_in(message):
    """Words he pasted back in quotes: a whole message, not a name or a single word."""
    m = QUOTED.search(message)
    return m[1].strip() if m and len(m[1].split()) >= 5 else ""


def without_quote(message):
    return " ".join(QUOTED.sub(" ", message, count=1).split())


def read_send(message):
    """{'to', 'channel'} for a plain "send it to Priya on WhatsApp", else None."""
    m = SEND.match(expand(message))
    if not m or m["rest"].strip().endswith("?") and re.match(r"\W*(?:did|have|has|is|was)\b", message, re.I):
        return None
    rest = m["rest"]
    via = VIA.search(rest)
    verb = re.search(r"\b(whats\s?app|e-?mail|mail)\s+(?:it|this|that)\b", message, re.I)
    rest = re.sub(r"\b(?:now|please|then|right away|for me|bro|bruh|mate|thanks)\b", " ", VIA.sub(" ", rest), flags=re.I)
    rest = re.sub(r"[^\w\s.'@+-]", " ", rest).strip(" .")
    to = ""
    if rest:
        t = TO.match(" " + rest)
        if not t:
            return None      # "send it at 9 saying..." is not plain
        to = "Darren" if SELF.search("to " + t["to"]) else t["to"]
        if re.fullmatch(r"(?:him|her|them)", to, re.I):
            to = ""
    word = (via or verb)
    channel = "" if not word else "email" if "mail" in word[1].lower() else "whatsapp"
    return {"to": to, "channel": channel}


def count_edit(body, change):
    """Exact edits by word count, which a small model gets wrong.
    Returns (new text or None, extra detail for the model or '')."""
    change = expand(change)
    m = re.search(r"\b(replace|change|swap|remove|delete|drop|cut)\s+(?:out\s+)?the\s+(last|first)\s+(?:(\d{1,2}|one|two|three|four|five|six)\s+)?words?\b"
                  r"(?:\s+(?:with|to|by|for)\s+(.+))?", change, re.I | re.S)
    if not m:
        return None, ""
    n = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6}.get((m[3] or "1").lower()) or int(m[3])
    words = [w for w in re.finditer(r"\S+", body) if re.search(r"\w", w[0])]
    if not 0 < n < len(words):
        return None, ""
    part = words[-n:] if m[2].lower() == "last" else words[:n]
    a, b = part[0].start(), part[-1].end()
    old = body[a:b].rstrip(".!?,")
    b = a + len(old)
    new = (m[4] or "").strip().strip("\"“”").rstrip(" .") if m[4] else ""
    if not new and re.match(r"replace|change|swap", m[1], re.I):
        return None, f"(the {m[2].lower()} {n} words are exactly: \"{old}\". Keep every other word the same.)"
    out = body[:a] + new + body[b:]
    out = re.sub(r"\s+([.,!?])", r"\1", re.sub(r"[ \t]{2,}", " ", out)).strip()
    return out[:1].upper() + out[1:], ""


def has_substance(said, tokens):
    """False for "can you send mails?" or "draft me a message": nothing says who or what."""
    return any(t not in FILL for t in tokens)

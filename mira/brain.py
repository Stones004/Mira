"""The model, behind one small interface. The rest of the code never knows which machine answered.

Plain HTTP instead of the openai package: same requests, about 40 MB less memory in the background.
"""
import http.client
import json
import socket
import urllib.error
import urllib.request
from dataclasses import dataclass

from .config import BrainConfig

# A system proxy must never see 127.0.0.1 traffic.
_direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))


@dataclass
class Reply:
    text: str
    prompt_tokens: int | None = None
    brain: str = ""
    truncated: bool = False


class BrainUnavailable(Exception):
    """No brain could be reached."""


class NotReady(BrainUnavailable):
    """The model can't be used right now. The text is meant for him."""


class BrainError(Exception):
    """A brain answered, but with an error (wrong model name, bad request...)."""


class LMStudioBrain:
    def __init__(self, cfg: BrainConfig):
        self.name, self.model, self.url = cfg.name, cfg.model, cfg.base_url.rstrip("/")
        self.timeout = cfg.timeout_seconds

    def _call(self, path, body=None):
        req = urllib.request.Request(self.url + path, json.dumps(body).encode() if body else None,
                                     {"Content-Type": "application/json", "Authorization": "Bearer lm-studio"})
        try:
            with _direct.open(req, timeout=self.timeout) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code >= 500:
                raise BrainUnavailable(f"{self.name}: server error {e.code}") from e
            try:
                why = e.read(2000).decode("utf-8", "replace")
            except OSError:
                why = ""
            raise BrainError(f"{self.name}: error {e.code} {why[:300]}") from e
        except (OSError, http.client.HTTPException) as e:   # refused, reset, timed out
            slow = isinstance(e, (TimeoutError, socket.timeout)) or isinstance(getattr(e, "reason", None), TimeoutError)
            raise BrainUnavailable(f"{self.name}: {'no answer in time' if slow else 'not reachable'}") from e
        except ValueError as e:
            raise BrainError(f"{self.name}: unreadable response") from e

    def chat(self, messages, *, temperature=0.6, max_tokens=700, schema=None) -> Reply:
        body = {"model": self.model, "messages": messages, "temperature": temperature,
                "max_tokens": max_tokens, "reasoning_effort": "none"}
        if schema:
            body["response_format"] = {"type": "json_schema",
                                       "json_schema": {"name": "output", "strict": True, "schema": schema}}
        r = self._call("/chat/completions", body)
        try:
            c = r["choices"][0]
            return Reply((c["message"].get("content") or "").strip(), (r.get("usage") or {}).get("prompt_tokens"),
                         self.name, c.get("finish_reason") == "length")
        except (KeyError, IndexError, TypeError, AttributeError) as e:
            raise BrainError(f"{self.name}: empty response") from e

    def models(self) -> list[str]:
        try:
            return [m["id"] for m in self._call("/models")["data"]]
        except (BrainError, KeyError, TypeError) as e:
            raise BrainUnavailable(f"{self.name}: no model list") from e


class BrainPool:
    """Tries brains in order. Only an unreachable brain moves on to the next one;
    a real error (such as a wrong model name) is raised so it gets fixed, not hidden."""

    def __init__(self, brains):
        self.brains = list(brains)

    def chat(self, messages, **kw) -> Reply:
        problems = []
        for b in self.brains:
            try:
                return b.chat(messages, **kw)
            except BrainUnavailable as e:
                problems.append(e)
        for e in problems:
            if isinstance(e, NotReady):
                raise e
        raise BrainUnavailable("; ".join(map(str, problems)) or "no brains configured")


class FakeBrain:
    """Scripted stand-in for tests and --fake. Items may be text, or an exception to raise."""

    def __init__(self, script=None, name="fake"):
        self.script, self.name, self.calls = list(script or []), name, []

    def chat(self, messages, **kw) -> Reply:
        self.calls.append({"messages": messages, **kw})
        if self.script:
            item = self.script.pop(0)
        elif kw.get("schema"):
            item = '{"tasks": [], "chat_only": true, "facts": []}'
        else:
            item = f"(fake reply {len(self.calls)})"
        if isinstance(item, Exception):
            raise item
        return Reply(item, None, self.name)

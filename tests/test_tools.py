from datetime import date
import pytest
from mira import tools


def test_quote_from_a_real_shaped_table(monkeypatch):
    pd = pytest.importorskip("pandas")
    import yfinance
    from mira.quote_worker import last_closes
    idx = pd.DatetimeIndex(["2026-12-22", "2026-12-23", "2026-12-24"], tz="Asia/Kolkata")
    table = pd.DataFrame({"Close": [100.0, 200.0, float("nan")]}, index=idx)
    monkeypatch.setattr(yfinance.Ticker, "history", lambda self, **k: table)
    assert last_closes("INFY.NS") == {"price": 200.0, "previous": 100.0, "date": "2026-12-23"}
    monkeypatch.setattr(yfinance.Ticker, "history", lambda self, **k: table.iloc[:0])
    assert last_closes("INFY.NS") == {"empty": True}


@pytest.mark.parametrize("out,want", [
    (b'noise\n{"price": 200.0, "previous": 100.0, "date": "2026-12-23"}\n', None),
    (b'{"empty": true}', "no recent price"), (b'{"error": "ConnectionError"}', "ConnectionError"), (b"", "couldn't get")])
def test_quote_process_output(monkeypatch, out, want):
    monkeypatch.setattr(tools.subprocess, "run", lambda *a, **k: type("P", (), {"stdout": out}))
    if want:
        with pytest.raises(tools.ToolError, match=want):
            tools.fetch_quote("INFY.NS")
    else:
        q = tools.fetch_quote("INFY.NS")
        assert q["date"] == date(2026, 12, 23) and "up 100.00%" in tools.quote_line("Infosys", q)


@pytest.fixture
def tavily(monkeypatch, tmp_path):
    import json, threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    state = {"code": 200, "seen": []}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass

        def do_POST(self):
            state["seen"].append((self.headers["Authorization"], json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            body = json.dumps({"results": [
                {"title": "A\u200bB\nC", "url": "https://x.example", "content": "b" * 900},
                {"title": "bad", "url": "javascript:alert(1)", "content": ""}]}).encode()
            self.send_response(state["code"]); self.send_header("Content-Length", str(len(body)))
            self.end_headers(); self.wfile.write(body)

    s = HTTPServer(("127.0.0.1", 0), H); threading.Thread(target=s.serve_forever, daemon=True).start()
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.setattr(tools, "TAVILY", f"http://127.0.0.1:{s.server_port}/search")
    monkeypatch.setattr(tools, "ROOT", tmp_path); monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    (tmp_path / "secrets.toml").write_text('tavily_api_key = "tvly-secret"')
    yield state, tmp_path
    s.shutdown()


def test_search_request_and_cleaning(tavily):
    state, _ = tavily
    r = tools.web_search("Namma Metro news")
    assert len(r) == 1 and r[0]["title"] == "A B C" and len(r[0]["text"]) == 400
    auth, body = state["seen"][0]
    assert auth == "Bearer tvly-secret" and body["topic"] == "news" and body["search_depth"] == "basic"
    tools.web_search("biryani near Koramangala"); assert state["seen"][1][1]["topic"] == "general"


@pytest.mark.parametrize("code,want", [(401, "rejected"), (429, "Too many"), (432, "used up"), (500, "error 500")])
def test_search_errors_are_plain_and_hide_the_key(tavily, code, want):
    tavily[0]["code"] = code
    with pytest.raises(tools.ToolError) as e:
        tools.web_search("x")
    assert want in str(e.value) and "secret" not in str(e.value).replace("secrets.toml", "")


def test_no_key_says_so_before_asking(tavily, a):
    (tavily[1] / "secrets.toml").unlink()
    o = a.web_search("x"); assert o.kind == "error" and "isn't set up" in o.message
    (tavily[1] / "secrets.toml").write_text('tavily_api_key = "tvly-..."'); assert tools.search_key() == ""
    (tavily[1] / "secrets.toml").write_text('tavily_api_key = oops'); assert a.web_search("x").kind == "error"


def test_reader_answer_with_an_invented_number_is_dropped():
    class B:
        def __init__(self, a): self.a = a
        def chat(self, m, **k):
            import json; from mira.brain import Reply
            return Reply(json.dumps({"answer": self.a}))
    res = [{"title": "Metro", "url": "u", "text": "Opens 4 June."}]
    assert tools.read_results(B("It opens 4 June. https://evil.example"), "q", res) == "It opens 4 June."
    assert tools.read_results(B("It opens 9 June."), "q", res) == ""

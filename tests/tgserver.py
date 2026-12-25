"""Stand-in for api.telegram.org."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOKEN, ME = "12345:" + "A" * 35, 777


class Server:
    def __init__(self):
        self.sent, self.calls, self.queue, self.fail, self.n = [], [], [], [], 0
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a): pass

            def do_POST(self):
                q = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                method = self.path.rsplit("/", 1)[1]
                code, body = 200, None
                if f"/bot{TOKEN}/" not in self.path:
                    code, body = 401, {"ok": False, "description": "Unauthorized"}
                elif outer.fail and method == "sendMessage":
                    code, extra = outer.fail.pop(0)
                    body = {"ok": False, "description": "nope", **extra}
                else:
                    body = {"ok": True, "result": outer.reply(method, q)}
                raw = json.dumps(body).encode()
                self.send_response(code); self.send_header("Content-Length", str(len(raw))); self.end_headers()
                self.wfile.write(raw)
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def reply(self, method, q):
        self.calls.append((method, q))
        if method == "getMe":
            return {"username": "mira_test_bot"}
        if method == "sendMessage":
            self.sent.append(q)
        if method == "getUpdates":
            end = time.time() + min(q.get("timeout", 0), 0.3)
            while True:
                self.queue = [u for u in self.queue if u["update_id"] >= q.get("offset", 0)]
                if self.queue or time.time() > end:
                    return list(self.queue)
                time.sleep(0.02)
        return True

    def msg(self, text=None, uid=ME, age=0, chat="private", **extra):
        self.n += 1
        m = {"message_id": self.n, "from": {"id": uid, "first_name": "D"}, "chat": {"id": uid, "type": chat},
             "date": int(time.time()) - age, **extra}
        if text is not None:
            m["text"] = text
        u = {"update_id": 1000 + self.n, "message": m}
        self.queue.append(u)
        return u

    def tap(self, data, uid=ME):
        self.n += 1
        u = {"update_id": 1000 + self.n, "callback_query": {"id": "q", "from": {"id": uid}, "data": data, "message": {"message_id": 1}}}
        self.queue.append(u)
        return u

    def buttons(self, i=-1):
        return {b["text"]: b["callback_data"] for row in self.sent[i].get("reply_markup", {}).get("inline_keyboard", []) for b in row if "callback_data" in b}

    def text(self):
        return "\n".join(s["text"] for s in self.sent)

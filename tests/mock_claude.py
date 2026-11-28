"""A scripted, non-streaming Claude Messages API for the AI-layer tests.

Each test installs ``RESPOND(body) -> dict`` (the JSON object the model would
return); the server wraps it in a Messages API response. Every request body is
kept in ``LOG``.
"""
from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOG: list[dict] = []
USAGE = {"input_tokens": 1000, "output_tokens": 200}


def default_respond(body: dict) -> dict:
    prompt = body["messages"][0]["content"]
    if "Name each directory" in prompt:
        ids = re.findall(r"^## (\S+)", prompt, re.M)
        return {"groups": [{"id": g, "name": f"名字:{g.split(':', 1)[-1]}", "summary": f"{g} 的说明"} for g in ids]}
    mod = re.search(r"Module `([^`]+)`", prompt).group(1)
    wanted = re.search(r"skip none, add none\): (.*)", prompt).group(1)
    ids = [] if wanted == "(none)" else wanted.split(", ")
    calls = []
    for n, code, cands in re.findall(r"^\[(\d+)\] line \d+ in \S+: `([^`]*)` → `[^`]*` — candidates: (.*)$", prompt, re.M):
        first = cands.split(" (", 1)[0]
        target = "" if "session." in code else first  # `session` is not one of ours
        calls.append({"site": int(n), "target": target, "confidence": "high", "reason": "构造函数就在上一行"})
    return {"summary": f"{mod} 的摘要", "symbols": [{"id": i, "summary": f"{i} 做的事"} for i in ids],
            "calls": calls, "links": []}


RESPOND = default_respond


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        LOG.append(body)
        data = RESPOND(body)
        if "__status__" in data:  # an API error, e.g. {"__status__": 400}
            raw = json.dumps({"type": "error", "error": {"type": "invalid_request_error", "message": "bad"}}).encode()
            self.send_response(data["__status__"])
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        msg = {"id": f"msg_{len(LOG)}", "type": "message", "role": "assistant", "model": body["model"],
               "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}],
               "stop_reason": "end_turn", "stop_sequence": None, "usage": dict(USAGE)}
        raw = json.dumps(msg).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def serve() -> ThreadingHTTPServer:
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv

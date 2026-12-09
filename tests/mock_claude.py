"""A scripted model for the AI-layer tests, behind a fake agent backend.

Each test installs ``RESPOND(body) -> dict``: the arguments the model passes to
the submit tool, or ``{"__status__": 400}`` for a failed request (the backend
then reports an error such as "400 …"). Every request is kept in ``LOG`` as
``{"model", "system", "messages": [{"role": "user", "content": prompt}], "tools"}``.
"""
from __future__ import annotations

import re
import threading
from pathlib import Path

from trigpoint.backends import Backend, Session

LOG: list[dict] = []
USAGE = {"input_tokens": 1000, "output_tokens": 200}
STATUS_TEXT = {400: "400 invalid_request_error: bad", 401: "401 invalid x-api-key",
               429: "429 rate_limit_error", 500: "500 internal server error"}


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


class FakeSession(Session):
    def __init__(self, backend: FakeBackend, system: str, tools: list[str], model: str):
        self.backend, self.system, self.tools, self.model = backend, system, tools, model
        self.aborted = False
        self.closed = False

    def prompt(self, message: str, timeout: float):
        self.aborted = False
        self.closed = False
        body = {"model": self.model, "system": self.system, "messages": [{"role": "user", "content": message}],
                "tools": list(self.tools)}
        LOG.append(body)
        data = RESPOND(body)
        if self.aborted or self.closed:
            yield {"type": "done", "aborted": True}
            return
        yield {"type": "usage", **USAGE}
        if "__status__" in data:
            yield {"type": "error", "message": STATUS_TEXT.get(data["__status__"], f"{data['__status__']} error")}
            yield {"type": "done", "aborted": False}
            return
        tool = "tp_submit_groups" if "Name each directory" in message else "tp_submit_module"
        yield {"type": "tool", "id": "call-1", "name": tool, "input": data}
        # like a backend that doesn't report what it accepted: Trigpoint checks the schema itself
        yield {"type": "tool_end", "id": "call-1", "name": tool, "ok": True, "answer": None}
        yield {"type": "done", "aborted": self.aborted}

    def reset(self):
        pass

    def abort(self):
        self.aborted = True

    def close(self):
        self.closed = True


class FakeBackend(Backend):
    name = "fake"
    label = "Fake"
    logged_in = True

    def __init__(self):
        self.sessions: list[FakeSession] = []
        self._lock = threading.Lock()

    def ready(self):
        return True

    def runtime_snapshot(self):
        return {"state": "ready", "detail": ""}

    def has_credentials(self):
        return self.logged_in

    def model(self):
        return "claude-opus-5-5"

    def open_session(self, *, system, tools, cwd: Path, thinking="medium", model=None, callback=None,
                     user_context=False):
        s = FakeSession(self, system, tools, model or self.model())
        s.user_context = user_context
        with self._lock:
            self.sessions.append(s)
        return s

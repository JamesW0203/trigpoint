"""Structured answers from the configured agent backend, with usage accounting.

The AI layer asks many small, independent questions (one per module, a few for
directory names). Each goes to a session of the agent backend (pi or Claude
Code, see :mod:`trigpoint.backends`) that has no tools but one submit tool,
whose parameters are the answer's JSON schema: tool calling gives a structured
answer on any model the backend supports. The tool checks the answer against
the schema (an invalid one goes back to the model, which tries again), and the
session stops as soon as a valid one is in, so no extra turn is paid for.

Sessions are long-lived processes in a small pool (``TRIGPOINT_AI_CONCURRENCY``,
default 4): one agent process runs one conversation at a time, so the pool size
is how many modules are explained in parallel. Each question starts from a reset
session, so no context carries over between modules.
"""
from __future__ import annotations

import os
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path

from trigpoint import agent_tools, config
from trigpoint.backends import Backend, BackendUnavailable, Session

DEFAULT_THINKING = "low"  # short, factual summaries; raise with TRIGPOINT_AI_THINKING
REQUEST_TIMEOUT = 10 * 60
MAX_REJECTED = 3  # invalid answers per question before giving up on it

# USD per million tokens (input, output), list prices, for estimates and for backends that
# don't report a cost. Keys are model ids without the provider prefix.
PRICES = {
    "claude-opus-5-5": (4.0, 20.0),
    "claude-opus-5": (5.0, 25.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-sonnet-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-fable-5-2": (8.0, 40.0),
}
# Used for budget accounting when a model's price is unknown and the backend reports none: the
# most expensive one above, so the budget still stops a run (it overstates rather than ignores).
UNKNOWN_PRICE = (8.0, 40.0)


class LLMError(RuntimeError):
    pass


class AuthError(LLMError):
    """The key or login is wrong or lacks access: every request would fail the same way."""


class ContentError(LLMError):
    """Caused by what was sent (refused, too long, no or malformed answer): likely to happen
    again for the same content, unlike a bad key or a network outage."""


class RateLimited(LLMError):
    """Rate-limited or overloaded even after the backend's own retries."""


def model_override() -> str | None:
    """A model just for the AI layer (``TRIGPOINT_AI_MODEL`` / ``ai_model``), in the backend's own
    notation; by default it uses the same model as the Q&A agent."""
    return os.environ.get("TRIGPOINT_AI_MODEL") or config.load_config().get("ai_model") or None


def thinking() -> str:
    return os.environ.get("TRIGPOINT_AI_THINKING") or os.environ.get("TRIGPOINT_AI_EFFORT") or DEFAULT_THINKING


def _bare(model_id: str) -> str:
    return model_id.split("/", 1)[-1].split(":", 1)[0]  # "anthropic/claude-opus-5-5:high" -> "claude-opus-5-5"


def price(model_id: str) -> tuple[float, float] | None:
    m = _bare(model_id or "")
    if m in PRICES:
        return PRICES[m]
    # dated or suffixed ids (`claude-opus-5-5-20261101`) price like their family
    best = max((k for k in PRICES if m.startswith(k + "-")), key=len, default=None)
    return PRICES[best] if best else None


def _status(*codes: str) -> str:
    # an HTTP status where providers put it: first in the message ("401 {...}", as pi reports
    # it) or after a word like status/code/HTTP; not any number that happens to be in the text
    c = "|".join(codes)
    return rf"^\W*({c})\b|\b(status|code|http|error)\W{{0,3}}\s*({c})\b"


_AUTH = re.compile(_status("401", "403") + r"|authentication_error|permission_error|invalid.?x-api-key|"
                   r"invalid api key|\bunauthori[sz]ed\b|not logged in|please run /login|credit balance", re.I)
_RATE = re.compile(_status("429", "529") + r"|rate_limit_error|rate.?limit(ed)?\b|overloaded|too many requests", re.I)
_CONTENT = re.compile(_status("400", "413", "422") + r"|invalid_request_error|prompt is too long|too long for|"
                      r"context (length|window)|maximum context|refusal|model refused|refused to", re.I)


def classify(message: str) -> LLMError:
    """Turn a backend's error text into the error class the run loop acts on."""
    if _AUTH.search(message):
        return AuthError(message)
    if _RATE.search(message):
        return RateLimited(message)
    if _CONTENT.search(message):
        return ContentError(message)
    return LLMError(message)


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    calls: int = 0
    reported_usd: float = 0.0   # what backends said requests cost
    estimated_usd: float = 0.0  # requests without a reported cost, at list (or the highest known) price
    unpriced: bool = False      # some request had neither a reported cost nor a known price
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def add(self, model_id: str, inp: int, out: int, cost: float | None = None) -> None:
        with self._lock:
            self.input_tokens += inp
            self.output_tokens += out
            self.calls += 1
            if cost is not None:
                self.reported_usd += cost
            else:
                p = price(model_id)
                if p is None:
                    self.unpriced = True
                p = p or UNKNOWN_PRICE
                self.estimated_usd += inp / 1e6 * p[0] + out / 1e6 * p[1]

    @property
    def cost_usd(self) -> float | None:
        """What the run cost, or None if part of it is unknown."""
        with self._lock:
            return None if self.unpriced else round(self.reported_usd + self.estimated_usd, 4)

    @property
    def budget_usd(self) -> float:
        """What the budget counts: reported costs, else list prices, unknown models at the highest known price."""
        with self._lock:
            return round(self.reported_usd + self.estimated_usd, 4)


class LLM:
    """A pool of backend sessions for submit-tool questions. Thread-safe."""

    def __init__(self, backend: Backend, cwd: Path, usage: Usage | None = None, size: int = 4):
        self.backend = backend
        self.cwd = cwd
        self.usage = usage or Usage()
        self.model = model_override() or backend.model()
        self.size = max(1, size)
        self._idle: list[tuple[tuple[str, tuple[str, ...]], Session]] = []
        self._all: list[Session] = []
        self._lock = threading.Lock()
        self._freed = threading.Condition(self._lock)
        self._closed = False

    def _acquire(self, setup: tuple[str, tuple[str, ...]]) -> Session:
        """An idle session set up with (system prompt, tools), opening one while the pool has room."""
        while True:
            old = None
            with self._lock:
                if self._closed:
                    raise LLMError("已停止")
                for i, (key, s) in enumerate(self._idle):
                    if key == setup:
                        del self._idle[i]
                        return s
                if len(self._all) >= self.size and self._idle:
                    _, old = self._idle.pop(0)  # pool full of other setups: replace an idle one
                    self._all.remove(old)
                s = None
                if len(self._all) < self.size:
                    s = self.backend.open_session(system=setup[0], tools=list(setup[1]), cwd=self.cwd,
                                                  thinking=thinking(), model=model_override())
                    self._all.append(s)
                else:
                    self._freed.wait(0.5)
            if old is not None:
                old.close()  # outside the lock: it can wait seconds for the process to end
            if s is not None:
                return s

    def _release(self, setup: tuple[str, tuple[str, ...]], session: Session) -> None:
        if not self._closed:
            try:
                session.reset()  # now, while idle, so the next question doesn't wait for it
            except Exception:
                session.close()
        with self._lock:
            if not self._closed:
                self._idle.append((setup, session))
                self._freed.notify()
                return
        session.close()

    def submit(self, system: str, prompt: str, tool: str, tools: list[str]) -> dict:
        """Ask once, in a fresh conversation; return the arguments of the model's ``tool`` call."""
        setup = (system, tuple(tools))
        try:
            session = self._acquire(setup)
        except BackendUnavailable as e:
            raise LLMError(str(e)) from e
        try:
            if self._closed:
                raise LLMError("已停止")
            got: dict | None = None
            err: str | None = None
            calls: dict = {}  # tool call id -> the arguments the model sent
            rejected: list[str] = []  # why submit calls were turned down
            early = self.backend.submit_checked_like_trigpoint
            stop_next = False
            for ev in session.prompt(prompt, timeout=REQUEST_TIMEOUT):
                t = ev["type"]
                if stop_next:
                    stop_next = False
                    session.abort()
                if t == "tool" and ev.get("name") == tool:
                    calls[ev.get("id")] = ev.get("input")
                    if early and got is None and not agent_tools.check_answer(tool, ev.get("input")):
                        # the plugin will accept it too, and holds its reply so no other turn starts:
                        # stop at the next event, which brings the message's final token count
                        got = ev.get("input")
                        stop_next = True
                        continue
                elif t == "tool_end" and ev.get("name") == tool and got is None:
                    # only a call the tool accepted: pi and the MCP server check the schema first and
                    # send an invalid (or cut-off) answer back to the model, which then tries again
                    args = ev.get("answer") if ev.get("answer") is not None else calls.get(ev.get("id"))
                    problems = ["the tool rejected it"] if not ev.get("ok") else agent_tools.check_answer(tool, args)
                    if problems:
                        rejected.append("; ".join(problems[:3]))
                        if len(rejected) >= MAX_REJECTED:
                            session.abort()  # it isn't converging: stop paying for attempts
                    else:
                        got = args
                        session.abort()  # the answer is in (pi already stops by itself): no other turn
                elif t == "usage":
                    self.usage.add(ev.get("model") or self.model, int(ev.get("input_tokens") or 0),
                                   int(ev.get("output_tokens") or 0), ev.get("cost_usd"))
                elif t == "error":
                    err = ev.get("message") or "模型调用出错"
            if self._closed:
                raise LLMError("已停止")
            if got is not None:
                return got
            if err:
                raise classify(err)
            if rejected:
                raise ContentError(f"{tool} 的答案不符合格式（{len(rejected)} 次）：{rejected[-1]}")
            raise ContentError(f"模型没有调用 {tool} 提交结果")
        finally:
            self._release(setup, session)

    def close(self) -> None:
        """Stop: abort what is in flight and end every session."""
        with self._lock:
            self._closed = True
            idle = [s for _, s in self._idle]
            busy = [s for s in self._all if s not in idle]
            self._idle.clear()
            self._freed.notify_all()
        for s in busy:
            try:
                s.abort()  # its submit() closes it once the prompt returns
            except Exception:
                pass
        for s in idle:
            try:
                s.close()
            except Exception:
                pass

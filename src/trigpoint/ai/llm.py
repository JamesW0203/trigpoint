"""Structured answers from the configured agent backend, with usage accounting.

The AI layer asks small, independent questions (one per module or directory the
user opens). Each goes to a session of the agent backend (pi or Claude
Code, see :mod:`trigpoint.backends`) that has no tools but one submit tool,
whose parameters are the answer's JSON schema: tool calling gives a structured
answer on any model the backend supports. The tool checks the answer against
the schema (an invalid one goes back to the model, which tries again), and the
session stops as soon as a valid one is in, so no extra turn is paid for.

Sessions are long-lived processes in a small pool (``TRIGPOINT_AI_CONCURRENCY``,
default 4): one agent process runs one conversation at a time, so the pool size
is how many modules can be explained at once. Each question starts from a reset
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
from trigpoint.i18n import tr

DEFAULT_THINKING = "low"  # short, factual summaries; raise with TRIGPOINT_AI_THINKING
REQUEST_TIMEOUT = 10 * 60
MAX_REJECTED = 3  # invalid answers per question before giving up on it


class LLMError(RuntimeError):
    pass


class AuthError(LLMError):
    """The agent is not logged in, or its login lacks access: every request would fail the same way."""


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
    """Tokens the backend reported. What they cost is the backend's business (an API key, a
    subscription or a coding plan), so Trigpoint only counts them."""
    input_tokens: int = 0
    output_tokens: int = 0
    calls: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def add(self, inp: int, out: int) -> None:
        with self._lock:
            self.input_tokens += inp
            self.output_tokens += out
            self.calls += 1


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
                    raise LLMError(tr("已停止", "Stopped"))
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
                raise LLMError(tr("已停止", "Stopped"))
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
                        if self.backend.usage_right_after_tool_call:
                            stop_next = True
                        else:
                            session.abort()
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
                    self.usage.add(int(ev.get("input_tokens") or 0), int(ev.get("output_tokens") or 0))
                    if ev.get("model"):
                        self.model = ev["model"]  # what answered, e.g. Claude Code's own default
                elif t == "error":
                    err = ev.get("message") or tr("模型调用出错", "The model call failed")
            if self._closed:
                raise LLMError(tr("已停止", "Stopped"))
            if got is not None:
                return got
            if err:
                raise classify(err)
            if rejected:
                raise ContentError(tr(f"{tool} 的答案不符合格式（{len(rejected)} 次）：{rejected[-1]}",
                                   f"{tool} answers did not fit the format ({len(rejected)} times): {rejected[-1]}"))
            raise ContentError(tr(f"模型没有调用 {tool} 提交结果", f"The model did not call {tool} to submit its result"))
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

"""Agent backends: the coding agents Trigpoint can drive, behind one interface.

Everything model-facing goes through a backend: the Q&A panel and the AI layer
(directory names, summaries, inferred edges). A backend owns how to start the
agent (it brings its own login and default model), and how Trigpoint's tools are
plugged into it (a pi extension, an MCP server for Claude Code, …). Adding one
(e.g. OpenCode) means writing a :class:`Backend` and a :class:`Session` here.

The user picks one on the page, with a model and an effort (see
:func:`trigpoint.config.agent_choice`): ``pi`` (default), ``claude-code`` or ``codex``.
Each backend lists what can be picked (:meth:`Backend.catalog`).

Sessions yield normalised events:

* ``{"type": "text_delta", "delta": str}``
* ``{"type": "tool", "id": str, "name": str, "input": dict}`` (a tool call started; Trigpoint's tools
  by their own names, without any prefix; the user's connectors as ``mcp__<server>__<tool>``, and the
  agent's tool for finding them, e.g. pi's ``tool_search``, by its own name)
* ``{"type": "tool_end", "id": str, "name": str, "ok": bool, "answer": dict | None}`` (it finished; ``ok``
  is False when the tool failed, e.g. arguments that don't match its schema; ``answer`` is a submit
  tool's arguments as the plugin accepted them, when the backend reports them)
* ``{"type": "status", "text": str}``
* ``{"type": "usage", "input_tokens": int, "output_tokens": int, "model": str}`` (``model``, the one
  that answered, when the agent says; what the request cost is the agent's business: an API key,
  a subscription or a coding plan)
* ``{"type": "error", "message": str}``
* ``{"type": "done", "aborted": bool}`` (always last)
"""
from __future__ import annotations

import shutil
import tempfile
import weakref
from abc import ABC, abstractmethod
from collections.abc import Iterator
from pathlib import Path

from trigpoint import config
from trigpoint.i18n import tr


class BackendUnavailable(RuntimeError):
    pass


class Session(ABC):
    """One conversation with the agent. Not thread-safe: one prompt at a time."""

    @abstractmethod
    def prompt(self, message: str, timeout: float) -> Iterator[dict]:
        """Send one user message; yield events until the agent settles (ends with ``done``)."""

    @abstractmethod
    def reset(self) -> None:
        """Forget the conversation (the next prompt starts fresh)."""

    @abstractmethod
    def abort(self) -> None:
        """Stop the current prompt as soon as possible. Safe to call from another thread."""

    @abstractmethod
    def close(self) -> None:
        """Release the process. The session may be reused: the next prompt starts it again."""

    def holds_context(self) -> bool:
        """True when the agent still has this conversation: something was said, and the process
        (or thread) it was said to is alive. False when the next prompt starts from nothing (never
        prompted, reset, closed, or the process died), so the Q&A replays its chat."""
        return False


class Backend(ABC):
    name: str = ""
    label: str = ""
    # the efforts (reasoning depth) this agent takes, in its own words, and the one used when the
    # user picked none; a model in the catalog can narrow them
    efforts: tuple[str, ...] = ("low", "medium", "high")
    default_effort: str = "medium"
    # True when the backend's plugin checks submit answers with exactly agent_tools.check_answer
    # (Trigpoint's own MCP server): a call that passes can be taken the moment it is made, before
    # the agent hears back and starts another turn. Otherwise wait for its ``tool_end``.
    submit_checked_like_trigpoint: bool = False
    # With such a call taken early: True when the token count of the message that made it comes in
    # the very next event (Claude Code), so stopping one event later still counts it; False when it
    # only comes after the tool has answered, which the MCP server holds back: stop at once.
    usage_right_after_tool_call: bool = True

    @abstractmethod
    def ready(self) -> bool:
        """Installed and runnable now."""

    def prepare_async(self) -> None:
        """Start installing whatever is missing, if the backend can do that itself."""

    def preparing(self) -> bool:
        return False

    @abstractmethod
    def runtime_snapshot(self) -> dict:
        """``{"state": ..., "detail": ...}`` for the UI."""

    @abstractmethod
    def has_credentials(self) -> bool:
        ...

    def model(self) -> str:
        """The model the next session uses, for display: the picked one, else the agent's default."""
        return self.chosen_model() or self.default_model() or tr(f"{self.label} 默认模型", f"{self.label} default model")

    def default_model(self) -> str | None:
        """The agent's own default model, when it says which that is."""
        return None

    def chosen_model(self) -> str | None:
        """The model the user picked for this agent; None: the agent's own default."""
        return config.agent_pick(self.name)["model"]

    def effort(self) -> str | None:
        """The effort the user picked for this agent, or its default."""
        e = config.agent_pick(self.name)["effort"]
        return e if e in self.efforts else self.default_effort

    def catalog(self) -> dict:
        """What the picker offers: ``{"models": [{"id", "label", "efforts"?, "default_effort"?}],
        "efforts": [...], "default_effort": str}``. A model may list only the efforts it supports.
        The user can also type any model id the agent understands."""
        return {"models": [], "efforts": list(self.efforts), "default_effort": self.default_effort}

    def login_hint(self) -> str:
        """What to tell the user when :meth:`has_credentials` is False."""
        return ""

    @abstractmethod
    def open_session(self, *, system: str, tools: list[str], cwd: Path, thinking: str | None = None,
                     model: str | None = None, callback: tuple[str, str] | None = None,
                     user_context: bool = False) -> Session:
        """A new session with ``system`` as its system prompt and only ``tools`` (agent_tools names).

        ``user_context``: the session runs in ``cwd`` (the analysed repository) with the user's own
        setup for the agent: their and the repository's CLAUDE.md / AGENTS.md, memory and
        skills, so it knows how their team works, and the MCP servers they configured for it (their
        connectors), whose tools it may call (the Q&A). Off, it starts from nothing but
        ``system`` with only ``tools`` (the AI layer's summaries: small, cheap, reproducible): Claude
        Code and Codex run in an empty directory, pi in ``cwd`` with its context files switched off.
        Either way the agent's own tools that run commands or touch files stay off, and the
        repository's own agent config (settings, hooks, MCP servers) is not loaded unless the user
        trusted that repository in the agent itself (Codex).

        ``thinking`` and ``model`` default to what the user picked (:meth:`effort`, :meth:`chosen_model`).
        ``callback`` is the Trigpoint server's (url, token) that read tools forward to."""


def session_dir() -> Path:
    """A private (0700) temp dir for one session's files: system prompt, tool specs, MCP config.
    Tie it to its session with :func:`remove_with`."""
    return Path(tempfile.mkdtemp(prefix="trigpoint-agent-"))


def remove_with(session: Session, d: Path) -> Session:
    """Delete ``d`` once ``session`` is gone (or at exit). Not on close(): a closed session can
    start its process again."""
    weakref.finalize(session, shutil.rmtree, d, True)
    return session


LABELS = {"pi": "pi", "claude-code": "Claude Code", "codex": "Codex"}
NAMES = list(config.AGENTS)


def selected() -> str:
    return config.agent_choice()["backend"]


def make(name: str | None = None) -> Backend:
    name = name or selected()
    if name == "claude-code":
        from trigpoint.backends.claude_code import ClaudeCodeBackend
        return ClaudeCodeBackend()
    if name == "codex":
        from trigpoint.backends.codex import CodexBackend
        return CodexBackend()
    if name != "pi":
        raise BackendUnavailable(tr(f"不认识的 agent 后端 {name!r}：可选 {'、'.join(NAMES)}",
                                    f"Unknown agent backend {name!r}: choose {', '.join(NAMES)}"))
    from trigpoint.backends.pi import PiBackend
    return PiBackend()

"""Agent backends: the coding agents Trigpoint can drive, behind one interface.

Everything model-facing goes through a backend: the Q&A panel and the AI layer
(directory names, summaries, inferred edges). A backend owns how to start the
agent (it brings its own login and default model), and how Trigpoint's tools are
plugged into it (a pi extension, an MCP server for Claude Code, …). Adding one
(e.g. OpenCode) means writing a :class:`Backend` and a :class:`Session` here.

Pick one with ``TRIGPOINT_AGENT`` (or ``agent_backend`` in config.json):
``pi`` (default) or ``claude-code``.

Sessions yield normalised events:

* ``{"type": "text_delta", "delta": str}``
* ``{"type": "tool", "id": str, "name": str, "input": dict}`` (a tool call started; names without any prefix)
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

import os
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


class Backend(ABC):
    name: str = ""
    label: str = ""
    # True when the backend's plugin checks submit answers with exactly agent_tools.check_answer
    # (Trigpoint's own MCP server): a call that passes can be taken the moment it is made, before
    # the agent hears back and starts another turn. Otherwise wait for its ``tool_end``.
    submit_checked_like_trigpoint: bool = False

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

    @abstractmethod
    def model(self) -> str:
        ...

    def login_hint(self) -> str:
        """What to tell the user when :meth:`has_credentials` is False."""
        return ""

    @abstractmethod
    def open_session(self, *, system: str, tools: list[str], cwd: Path, thinking: str = "medium",
                     model: str | None = None, callback: tuple[str, str] | None = None) -> Session:
        """A new session with ``system`` as its system prompt and only ``tools`` (agent_tools names).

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


def selected() -> str:
    return (os.environ.get("TRIGPOINT_AGENT") or config.load_config().get("agent_backend") or "pi").strip().lower()


def make(name: str | None = None) -> Backend:
    name = name or selected()
    if name in ("claude", "claude-code", "claude_code"):
        from trigpoint.backends.claude_code import ClaudeCodeBackend
        return ClaudeCodeBackend()
    if name != "pi":
        raise BackendUnavailable(tr(f"不认识的 agent 后端 {name!r}：可选 pi、claude-code", f"Unknown agent backend {name!r}: choose pi or claude-code"))
    from trigpoint.backends.pi import PiBackend
    return PiBackend()


NAMES = ["pi", "claude-code"]

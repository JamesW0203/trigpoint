"""The Claude Code backend, driven headless: ``claude -p`` with stream-json in and out.

Trigpoint's tools reach Claude Code as an MCP server (``python -m
trigpoint.mcp_server``), and only those: built-in tools are switched off
(``--tools ""``), other MCP servers are ignored (``--strict-mcp-config``), and
the process runs in an empty directory so no CLAUDE.md, settings or hooks from
the analysed repo load. Credentials are Claude Code's own (its login, or
``ANTHROPIC_API_KEY`` / the key saved in Trigpoint).
"""
from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import trigpoint
from trigpoint import agent_tools, config
from trigpoint.backends import Backend, BackendUnavailable, Session, remove_with, session_dir

DEFAULT_MODEL = "claude-opus-5-5"
MCP_NAME = "trigpoint"
PREFIX = f"mcp__{MCP_NAME}__"
# Keep the user's own Claude Code context out of Trigpoint's requests: their global CLAUDE.md and
# auto-memory would otherwise be sent with every question (the empty cwd already keeps the
# analysed repo's CLAUDE.md out).
QUIET_ENV = {"CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
KILL_AFTER = 5.0  # seconds between an abort's SIGTERM and SIGKILL
EFFORT = {"off": "low", "minimal": "low", "low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh"}


def _end(proc: subprocess.Popen, force: bool = False) -> None:
    """Stop Claude Code. On Windows an npm install runs it through claude.cmd, so end the whole
    process tree: ending cmd.exe alone would leave node answering on our pipes."""
    if os.name == "nt":  # terminate() is TerminateProcess there anyway: forceful
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
        return
    if force:
        proc.kill()
    else:
        proc.terminate()


def claude_path() -> str | None:
    return os.environ.get("TRIGPOINT_CLAUDE") or shutil.which("claude")


class ClaudeSession(Session):
    """One long-lived ``claude -p --input-format stream-json`` process per conversation.

    Claude Code has no "new conversation" command on this channel, so reset() ends
    the process and starts the next one straight away, so it is up by the next prompt."""

    def __init__(self, backend: ClaudeCodeBackend, argv: list[str], env: dict, cwd: Path):
        self.backend, self.argv, self.env, self.cwd = backend, argv, env, cwd
        self.proc: subprocess.Popen | None = None
        self.events: queue.Queue = queue.Queue()
        self.stderr_tail: list[str] = []
        self.key: str | None = None
        self._aborted = False
        self._dirty = False

    # -- process -----------------------------------------------------------------
    @property
    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def _ensure(self) -> subprocess.Popen:
        key = config.api_key()
        if self.alive and key != self.key:
            self.close()
        if not self.alive:
            env = dict(self.env)
            env.pop("ANTHROPIC_API_KEY", None)  # the env was captured earlier: use the key as it is now
            if key:
                env["ANTHROPIC_API_KEY"] = key
            self.key = key
            self.events = queue.Queue()
            self.stderr_tail = []
            self.proc = subprocess.Popen(self.argv, cwd=self.cwd, env=env, stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            threading.Thread(target=self._read_stdout, args=(self.proc, self.events), daemon=True).start()
            threading.Thread(target=self._read_stderr, args=(self.proc,), daemon=True).start()
            self._dirty = False
        return self.proc

    @staticmethod
    def _read_stdout(proc: subprocess.Popen, events: queue.Queue):
        assert proc.stdout
        for raw in iter(proc.stdout.readline, b""):
            try:
                events.put(json.loads(raw))
            except ValueError:
                continue
        events.put({"type": "_exit"})

    def _read_stderr(self, proc: subprocess.Popen):
        assert proc.stderr
        for raw in iter(proc.stderr.readline, b""):
            self.stderr_tail = (self.stderr_tail + [raw.decode("utf-8", "replace").rstrip()])[-20:]

    # -- session -----------------------------------------------------------------
    def prompt(self, message: str, timeout: float) -> Iterator[dict]:
        try:
            yield from self._prompt(message, timeout)
        finally:
            self._aborted = False  # an abort is for this prompt (or the one about to start), not later ones

    def _prompt(self, message: str, timeout: float) -> Iterator[dict]:
        if self._aborted:  # stopped before the question went out
            yield {"type": "done", "aborted": True}
            return
        try:
            proc = self._ensure()
            assert proc.stdin
            line = {"type": "user", "message": {"role": "user", "content": message}}
            proc.stdin.write(json.dumps(line, ensure_ascii=False).encode() + b"\n")
            proc.stdin.flush()
            if self._aborted:
                self.abort()  # stopped while it was being sent: end the process that just got it
        except (OSError, BackendUnavailable) as e:
            yield {"type": "error", "message": f"Claude Code 启动失败：{e}"}
            yield {"type": "done", "aborted": False}
            return
        self._dirty = True
        events = self.events
        deadline = time.time() + timeout
        usage: dict[str, dict] = {}  # per assistant message id: its usage so far
        reported: set[str] = set()  # messages whose final usage was already yielded
        current: str | None = None  # the message being streamed
        names: dict[str, str] = {}  # tool_use id -> tool name, to label the results
        model = self.backend.model()
        while True:
            try:
                ev = events.get(timeout=1)
            except queue.Empty:
                if time.time() > deadline:
                    self.abort()
                    yield {"type": "error", "message": "回答超时，已中止"}
                    yield {"type": "done", "aborted": True}
                    return
                continue
            t = ev.get("type")
            if t == "_exit":
                rest = {k: v for k, v in usage.items() if k not in reported}
                if rest:
                    yield self._usage_event(model, rest)
                if not self._aborted:
                    tail = " / ".join(self.stderr_tail[-3:])
                    yield {"type": "error", "message": "Claude Code 意外退出" + (f"：{tail}" if tail else "")}
                yield {"type": "done", "aborted": self._aborted}
                return
            if t == "stream_event":
                e = ev.get("event") or {}
                d = e.get("delta") or {}
                if e.get("type") == "content_block_delta" and d.get("type") == "text_delta":
                    yield {"type": "text_delta", "delta": d.get("text", "")}
                elif e.get("type") == "message_start":
                    msg = e.get("message") or {}
                    current = msg.get("id")
                    model = msg.get("model") or model
                    if current:
                        usage[current] = dict(msg.get("usage") or {})
                elif e.get("type") == "message_delta" and current and e.get("usage"):
                    # the final output count arrives here, after the content blocks (a tool call
                    # included); report it now, since Trigpoint may end the process right after
                    usage[current].update({k: v for k, v in e["usage"].items() if v is not None})
                    reported.add(current)
                    yield self._usage_event(model, {current: usage[current]})
            elif t == "assistant":
                m = ev.get("message") or {}
                model = m.get("model") or model
                if m.get("id") and m.get("usage") and m["id"] not in usage:
                    usage[m["id"]] = dict(m["usage"])  # without partial messages: the best there is
                for block in m.get("content") or []:
                    if block.get("type") == "tool_use":
                        name = (block.get("name") or "").removeprefix(PREFIX)
                        names[block.get("id")] = name
                        yield {"type": "tool", "id": block.get("id"), "name": name, "input": block.get("input") or {}}
            elif t == "user":
                content = (ev.get("message") or {}).get("content")
                for block in content if isinstance(content, list) else []:
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        tid = block.get("tool_use_id")
                        yield {"type": "tool_end", "id": tid, "name": names.get(tid, ""),
                               "ok": not block.get("is_error"), "answer": None}
            elif t == "system" and ev.get("subtype") == "api_retry":
                yield {"type": "status", "text": f"模型调用失败，正在重试（{ev.get('attempt')}/{ev.get('max_retries')}）"}
            elif t == "result":
                if reported:  # usage went out per message: add what is left, at list price
                    rest = {k: v for k, v in usage.items() if k not in reported}
                    if rest:
                        yield self._usage_event(model, rest)
                else:  # the turn's totals, with Claude Code's own cost when it has one
                    u = ev.get("usage") or {}
                    cost = ev.get("total_cost_usd")
                    yield {"type": "usage", "model": model,
                           "input_tokens": int(u.get("input_tokens") or 0)
                           + int(u.get("cache_read_input_tokens") or 0) + int(u.get("cache_creation_input_tokens") or 0),
                           "output_tokens": int(u.get("output_tokens") or 0),
                           "cost_usd": float(cost) if cost else None}  # 0 = it couldn't price it: estimate
                if ev.get("is_error") or ev.get("subtype") not in (None, "success"):
                    errs = ev.get("errors") or []
                    yield {"type": "error", "message": str(ev.get("result") or "; ".join(map(str, errs))
                                                            or ev.get("subtype") or "模型调用出错")}
                yield {"type": "done", "aborted": False}
                return

    @staticmethod
    def _usage_event(model: str, usage: dict[str, dict]) -> dict:
        inp = sum(int(u.get("input_tokens") or 0) + int(u.get("cache_read_input_tokens") or 0)
                  + int(u.get("cache_creation_input_tokens") or 0) for u in usage.values())
        out = sum(int(u.get("output_tokens") or 0) for u in usage.values())
        return {"type": "usage", "model": model, "input_tokens": inp, "output_tokens": out, "cost_usd": None}

    def reset(self) -> None:
        self._aborted = False
        if self._dirty:
            self.close()
            try:
                self._ensure()  # warm: the next prompt doesn't wait for Claude Code to boot
            except OSError:
                pass  # reported by the next prompt

    def abort(self) -> None:
        self._aborted = True
        proc = self.proc
        if proc is not None and proc.poll() is None:
            _end(proc)  # the turn is over for us; a reset starts a fresh process anyway
            t = threading.Timer(KILL_AFTER, lambda: proc.poll() is None and _end(proc, force=True))
            t.daemon = True
            t.start()

    def close(self) -> None:
        if self.proc is not None:
            if self.proc.poll() is None:
                try:
                    self.proc.stdin.close()
                    self.proc.wait(3)
                except Exception:
                    pass
                if self.proc.poll() is None:  # didn't exit on its own: no orphans
                    _end(self.proc, force=True)
                    try:
                        self.proc.wait(3)
                    except subprocess.TimeoutExpired:
                        pass
            self.proc = None


class ClaudeCodeBackend(Backend):
    name = "claude-code"
    label = "Claude Code"
    submit_checked_like_trigpoint = True  # mcp_server.py checks with agent_tools.validate

    def ready(self) -> bool:
        return claude_path() is not None

    def runtime_snapshot(self) -> dict:
        path = claude_path()
        return {"state": "ready" if path else "error", "node": None, "pi": None, "claude": path,
                "detail": "" if path else "没找到 claude 命令：先安装 Claude Code（brew install --cask claude-code，"
                                           "或 npm i -g @anthropic-ai/claude-code），"
                                           "或用 TRIGPOINT_CLAUDE 指定路径"}

    def has_credentials(self) -> bool:
        # Claude Code signs in by itself (its login or a key); a missing login shows up as an error on use.
        return self.ready()

    def model(self) -> str:
        return os.environ.get("TRIGPOINT_CLAUDE_MODEL") or config.load_config().get("claude_model") or DEFAULT_MODEL

    def argv(self, *, system_file: Path, mcp_config: Path, thinking: str, model: str | None) -> list[str]:
        return [
            claude_path() or "claude", "-p",
            "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
            "--include-partial-messages", "--no-session-persistence",
            "--model", model or self.model(), "--effort", EFFORT.get(thinking, "medium"),
            "--system-prompt-file", str(system_file),
            "--tools", "",  # no built-in tools: no shell, no file edits
            "--strict-mcp-config", "--mcp-config", str(mcp_config),
            "--allowedTools", f"mcp__{MCP_NAME}",
            "--permission-mode", "dontAsk",
            "--setting-sources", "user",
            "--disable-slash-commands",
        ]

    def open_session(self, *, system: str, tools: list[str], cwd: Path, thinking: str = "medium",
                     model: str | None = None, callback: tuple[str, str] | None = None) -> ClaudeSession:
        if not self.ready():
            raise BackendUnavailable(self.runtime_snapshot()["detail"])
        d = session_dir()
        system_file = d / "system.md"
        system_file.write_text(system, encoding="utf-8")
        (d / "cwd").mkdir()  # an empty working dir: nothing of the analysed repo's auto-loads
        server_env = {"TRIGPOINT_TOOL_SPECS": str(agent_tools.write_specs(tools, d)),
                      "PYTHONPATH": str(Path(trigpoint.__file__).resolve().parent.parent)}  # just trigpoint's:
        # all of sys.path may hold the analysed repo (python -m trigpoint run there), whose modules
        # must not shadow the standard library in a process that holds the callback token
        if callback:
            server_env["TRIGPOINT_URL"], server_env["TRIGPOINT_TOKEN"] = callback
        mcp = {"mcpServers": {MCP_NAME: {"type": "stdio", "command": sys.executable,
                                         "args": ["-m", "trigpoint.mcp_server"], "env": server_env}}}
        # a file in the private session dir, not the command line: it carries the callback token
        mcp_file = d / "mcp.json"
        mcp_file.touch(mode=0o600)
        mcp_file.write_text(json.dumps(mcp), encoding="utf-8")
        env = {**os.environ, **QUIET_ENV}
        return remove_with(ClaudeSession(self, self.argv(system_file=system_file, mcp_config=mcp_file,
                                                         thinking=thinking, model=model), env, d / "cwd"), d)

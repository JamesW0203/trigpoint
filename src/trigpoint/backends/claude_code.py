"""The Claude Code backend, driven headless: ``claude -p`` with stream-json in and out.

Trigpoint's tools reach Claude Code as an MCP server (``python -m
trigpoint.mcp_server``). Built-in tools are switched off (``--tools``), so nothing runs commands or
edits files.

The Q&A runs with the user's context (``user_context``): in the analysed repo, with their and the
repo's CLAUDE.md, their auto-memory, settings and skills (the Skill tool is the one built-in tool
left on), and their own MCP servers (their connectors: user and local scope, plugins, claude.ai),
so it answers the way their team works. Those tools are let through by Trigpoint's MCP server,
which answers Claude Code's permission prompts (``tp_approve``: MCP tools run, nothing else).
The repo's own settings, skills and ``.mcp.json`` stay out: headless Claude Code skips the
workspace trust check, and they can run commands. The AI layer's sessions run in an empty directory
with none of that: no CLAUDE.md, memory, project settings, skills or other MCP servers
(``--strict-mcp-config``). Login and model are Claude Code's own; Trigpoint only passes a model or
effort when the user picks one on the page.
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
from trigpoint import agent_tools
from trigpoint.backends import Backend, BackendUnavailable, Session, remove_with, session_dir
from trigpoint.i18n import tr

MCP_NAME = "trigpoint"
PREFIX = f"mcp__{MCP_NAME}__"
APPROVE = PREFIX + agent_tools.APPROVE
# Without the user's context (the AI layer), keep their global CLAUDE.md and auto-memory out too:
# they would otherwise be sent with every summary (the empty cwd keeps the repo's out).
QUIET_ENV = {"CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
REPO_CLAUDE_MD_ENV = {"CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD": "1"}  # the Q&A: see argv
KILL_AFTER = 5.0  # seconds a stop may take before the process is ended, and between SIGTERM and SIGKILL
LIGHTEST = {"off": "low", "minimal": "low", "none": "low"}  # other agents' lighter levels: Claude Code's lightest
# the model aliases Claude Code resolves to the current version of each family (any full model id works too)
MODELS = [("opus", "Opus"), ("sonnet", "Sonnet"), ("haiku", "Haiku")]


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
        self._aborted = False
        self._dirty = False
        self._write_lock = threading.Lock()  # a stop is written from another thread
        self._turn = 0  # counts prompts: a late fallback stop must not end a later one
        self._settled = True  # the current prompt got its result

    # -- process -----------------------------------------------------------------
    @property
    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def holds_context(self) -> bool:
        return self.alive and self._dirty

    def _ensure(self) -> subprocess.Popen:
        if not self.alive:
            self.events = queue.Queue()
            self.stderr_tail = []
            self.proc = subprocess.Popen(self.argv, cwd=self.cwd, env=self.env, stdin=subprocess.PIPE,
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
            self._settled = True  # returned: no turn of ours is in flight (it ended, or its process did)

    def _prompt(self, message: str, timeout: float) -> Iterator[dict]:
        if self._aborted:  # stopped before the question went out
            yield {"type": "done", "aborted": True}
            return
        try:
            proc = self._ensure()
            self._turn += 1
            self._settled = False
            self._write(proc, {"type": "user", "message": {"role": "user", "content": message}})
            if self._aborted:
                self.abort()  # stopped while it was being sent: interrupt the turn that just started
        except (OSError, BackendUnavailable) as e:
            yield {"type": "error", "message": tr(f"Claude Code 启动失败：{e}", f"Claude Code failed to start: {e}")}
            yield {"type": "done", "aborted": False}
            return
        self._dirty = True
        events = self.events
        deadline = time.time() + timeout
        usage: dict[str, dict] = {}  # per assistant message id: its usage so far
        reported: set[str] = set()  # messages whose final usage was already yielded
        current: str | None = None  # the message being streamed
        names: dict[str, str] = {}  # tool_use id -> tool name, to label the results
        model: str | None = None  # the model that answered, as Claude Code reports it
        while True:
            try:
                ev = events.get(timeout=1)
            except queue.Empty:
                if time.time() > deadline:
                    self._aborted = True
                    self._kill()  # stuck: the process goes, a reset starts a fresh one
                    yield {"type": "error", "message": tr("回答超时，已中止", "The answer timed out and was stopped")}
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
                    yield {"type": "error", "message": tr("Claude Code 意外退出", "Claude Code quit unexpectedly") + (f": {tail}" if tail else "")}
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
                yield {"type": "status", "text": tr(f"模型调用失败，正在重试（{ev.get('attempt')}/{ev.get('max_retries')}）",
                                                    f"The model call failed, retrying ({ev.get('attempt')}/{ev.get('max_retries')})")}
            elif t == "result":
                self._settled = True
                if reported:  # usage went out per message: add what is left
                    rest = {k: v for k, v in usage.items() if k not in reported}
                    if rest:
                        yield self._usage_event(model, rest)
                else:  # the turn's totals
                    yield self._usage_event(model, {"turn": ev.get("usage") or {}})
                if self._aborted:  # interrupted: Claude Code reports that as an error, it's a stop
                    yield {"type": "done", "aborted": True}
                    return
                if ev.get("is_error") or ev.get("subtype") not in (None, "success"):
                    errs = ev.get("errors") or []
                    yield {"type": "error", "message": str(ev.get("result") or "; ".join(map(str, errs))
                                                            or ev.get("subtype") or tr("模型调用出错", "The model call failed"))}
                yield {"type": "done", "aborted": False}
                return

    @staticmethod
    def _usage_event(model: str | None, usage: dict[str, dict]) -> dict:
        inp = sum(int(u.get("input_tokens") or 0) + int(u.get("cache_read_input_tokens") or 0)
                  + int(u.get("cache_creation_input_tokens") or 0) for u in usage.values())
        out = sum(int(u.get("output_tokens") or 0) for u in usage.values())
        return {"type": "usage", "input_tokens": inp, "output_tokens": out, **({"model": model} if model else {})}

    def reset(self) -> None:
        # a stop that came meanwhile stays for the next prompt (prompt() clears it when that ends)
        if self._dirty:
            self.close()
            if self._aborted:
                return  # stopped: the next prompt returns at once, no process needed
            try:
                self._ensure()  # warm: the next prompt doesn't wait for Claude Code to boot
            except OSError:
                pass  # reported by the next prompt

    def abort(self) -> None:
        """Interrupt the answer the way Claude Code's own Esc does: the process and the
        conversation stay (the next question sees what was said so far)."""
        self._aborted = True
        proc, turn = self.proc, self._turn
        if proc is None or proc.poll() is not None:
            return
        try:
            self._write(proc, {"type": "control_request", "request_id": f"stop-{turn}",
                               "request": {"subtype": "interrupt"}})
        except (OSError, ValueError):
            self._kill()
            return
        # a Claude Code that doesn't wind down in time is ended
        t = threading.Timer(KILL_AFTER, lambda: self.proc is proc and self._turn == turn
                            and not self._settled and self._kill())
        t.daemon = True
        t.start()

    def _write(self, proc: subprocess.Popen, rec: dict) -> None:
        assert proc.stdin
        with self._write_lock:
            proc.stdin.write(json.dumps(rec, ensure_ascii=False).encode() + b"\n")
            proc.stdin.flush()

    def _kill(self) -> None:
        proc = self.proc
        if proc is not None and proc.poll() is None:
            _end(proc)
            t = threading.Timer(KILL_AFTER, lambda: proc.poll() is None and _end(proc, force=True))
            t.daemon = True
            t.start()

    def close(self) -> None:
        proc, self.proc = self.proc, None  # taken first: two threads may close it at once
        if proc is not None and proc.poll() is None:
            try:
                proc.stdin.close()
                proc.wait(3)
            except Exception:
                pass
            if proc.poll() is None:  # didn't exit on its own: no orphans
                _end(proc, force=True)
                try:
                    proc.wait(3)
                except subprocess.TimeoutExpired:
                    pass


class ClaudeCodeBackend(Backend):
    name = "claude-code"
    label = "Claude Code"
    submit_checked_like_trigpoint = True  # mcp_server.py checks with agent_tools.validate
    efforts = ("low", "medium", "high", "xhigh", "max")  # claude --effort

    def ready(self) -> bool:
        return claude_path() is not None

    def runtime_snapshot(self) -> dict:
        path = claude_path()
        return {"state": "ready" if path else "error", "node": None, "pi": None, "claude": path,
                "detail": "" if path else tr("没找到 claude 命令：先安装 Claude Code（brew install --cask claude-code，"
                                              "或 npm i -g @anthropic-ai/claude-code），或用 TRIGPOINT_CLAUDE 指定路径",
                                              "No claude command: install Claude Code (brew install --cask claude-code, "
                                              "or npm i -g @anthropic-ai/claude-code), or set its path in TRIGPOINT_CLAUDE")}

    def has_credentials(self) -> bool:
        # Claude Code signs in by itself (its login or a key); a missing login shows up as an error on use.
        return self.ready()

    def argv(self, *, system_file: Path, mcp_config: Path, thinking: str, model: str | None,
             repo: Path | None = None) -> list[str]:
        """``repo``: the Q&A, with the user's context in that repository (see :meth:`open_session`)."""
        # with the user's context: their skills too, through Claude Code's Skill tool (it only reads them)
        tools = ["Skill"] if repo else []
        return [
            claude_path() or "claude", "-p",
            "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
            "--include-partial-messages", "--no-session-persistence",
            *(["--model", m] if (m := model or self.chosen_model()) else []),
            "--effort", LIGHTEST.get(thinking, thinking) if LIGHTEST.get(thinking, thinking) in self.efforts
            else self.default_effort,
            "--system-prompt-file", str(system_file),
            "--tools", ",".join(tools),  # no other built-in tools: no shell, no file reads or edits
            # with the user's context, their MCP servers come along; without it, only ours
            *([] if repo else ["--strict-mcp-config"]), "--mcp-config", str(mcp_config),
            "--allowedTools", ",".join([f"mcp__{MCP_NAME}", *tools]),
            # whatever else asks to run goes to our MCP server, which lets MCP tools through: the
            # model never sees that tool itself
            "--permission-mode", "default", "--permission-prompt-tool", APPROVE,
            "--disallowedTools", APPROVE,
            # only the user's own settings, never the repository's (project or local): `claude -p` skips
            # the workspace trust check, and a repository cloned just to read it could otherwise run
            # commands (hooks, apiKeyHelper) or send the request and its key elsewhere (env)
            "--setting-sources", "user",
            # the repository's CLAUDE.md all the same: as an added directory, which loads its
            # CLAUDE.md (CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD) and none of its settings
            *(["--add-dir", str(repo)] if repo else ["--disable-slash-commands"]),
        ]

    def catalog(self) -> dict:
        return {"models": [{"id": i, "label": label} for i, label in MODELS], "efforts": list(self.efforts),
                "default_effort": self.default_effort}

    def open_session(self, *, system: str, tools: list[str], cwd: Path, thinking: str | None = None,
                     model: str | None = None, callback: tuple[str, str] | None = None,
                     user_context: bool = False) -> ClaudeSession:
        if not self.ready():
            raise BackendUnavailable(self.runtime_snapshot()["detail"])
        d = session_dir()
        system_file = d / "system.md"
        system_file.write_text(system, encoding="utf-8")
        if not user_context:
            cwd = d / "cwd"
            cwd.mkdir()  # an empty working dir: nothing of the analysed repo's auto-loads
        server_env = {"TRIGPOINT_TOOL_SPECS": str(agent_tools.write_specs([*tools, agent_tools.APPROVE], d)),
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
        env = {**os.environ, **REPO_CLAUDE_MD_ENV} if user_context else {**os.environ, **QUIET_ENV}
        argv = self.argv(system_file=system_file, mcp_config=mcp_file, thinking=thinking or self.effort(),
                         model=model, repo=cwd if user_context else None)
        return remove_with(ClaudeSession(self, argv, env, cwd), d)

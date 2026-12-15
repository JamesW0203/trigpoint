"""The Codex backend, driven over ``codex app-server`` (JSON-RPC on stdin/stdout).

Trigpoint's tools reach Codex as an MCP server (``python -m trigpoint.mcp_server``, the same one
Claude Code uses). Codex's shell, image, planning, multi-agent, goal, web-search, app and plugin
tools are switched off for each thread, skills and hooks don't load and the sandbox is read-only.
Threads are ephemeral. The Q&A's (``user_context``) run in the analysed repo, with its AGENTS.md,
the user's memories and the user's own MCP servers (their connectors); the AI layer's run in an
empty directory with none of these. The only approvals Trigpoint gives are for MCP tool calls
(a connector's tool that isn't marked read-only asks first); anything else asked for is declined.
(Codex sends the user's global ``~/.codex/AGENTS.md`` either way: no setting turns that off.)

Login, model provider and default model are Codex's own (``codex login``); Trigpoint only passes a
model or effort when the user picks one on the page, from the models Codex lists for their account.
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
from trigpoint.i18n import tr

MCP_NAME = "trigpoint"
START_TIMEOUT = 60.0  # seconds for the app server to answer a setup request
PROBE_TTL = 30.0  # seconds a login/models answer is reused
# Everything Codex would add on its own: tools that run commands, look at images, plan, spawn agents,
# set goals, search the web, or reach apps and plugins; hooks, memories and skill instructions; and
# the analysed repo's AGENTS.md (the thread's cwd is empty anyway). Checked against codex 0.174.
LOCKDOWN = {
    "features": {"shell_tool": False, "unified_exec": False, "view_image": False, "image_generation": False,
                 "multi_agent": False, "goals": False, "hooks": False, "memories": False, "apps": False,
                 "plugins": False, "request_permissions_tool": False},
    "tools": {"experimental_request_user_input": {"enabled": False}, "update_plan": {"enabled": False}},
    "skills": {"include_instructions": False},
    "web_search": "disabled",
    "project_doc_max_bytes": 0,
}


def lockdown(user_context: bool) -> dict:
    """The thread's config. With the user's context (the Q&A), the repository's AGENTS.md and the
    user's memories stay as they set them; skills stay off all the same, since reading one takes a
    file tool these threads don't have."""
    if not user_context:
        return LOCKDOWN
    features = {k: v for k, v in LOCKDOWN["features"].items() if k != "memories"}
    return {**{k: v for k, v in LOCKDOWN.items() if k != "project_doc_max_bytes"}, "features": features}


def codex_path() -> str | None:
    return os.environ.get("TRIGPOINT_CODEX") or shutil.which("codex")


def _end(proc: subprocess.Popen, force: bool = False) -> None:
    if os.name == "nt":  # an npm install runs it through codex.cmd: end the whole tree
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
    elif force:
        proc.kill()
    else:
        proc.terminate()


def answer(request: dict) -> dict:
    """What Trigpoint says to a request Codex makes of it: yes to running an MCP tool (the user's
    connectors; Trigpoint's own are read-only and never ask), no to anything else (commands, file
    changes, more permissions, questions)."""
    params = request.get("params") or {}
    meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
    if request.get("method") == "mcpServer/elicitation/request" and meta.get("codex_approval_kind") == "mcp_tool_call":
        return {"id": request["id"], "result": {"action": "accept", "content": {}}}
    return {"id": request["id"], "error": {"code": -32601, "message": "not supported by Trigpoint"}}


class AppServer:
    """One ``codex app-server`` child: requests and their responses, notifications on a queue.
    Requests Codex makes of us are answered by :func:`answer`."""

    def __init__(self, argv: list[str], cwd: Path, env: dict):
        self.proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE)
        self.events: queue.Queue = queue.Queue()
        self.responses: dict[int, dict] = {}
        self._cv = threading.Condition()
        self._write = threading.Lock()
        self._next = 0
        self._ignored: set[int] = set()  # requests whose answer nobody waits for
        self.stderr_tail: list[str] = []
        threading.Thread(target=self._read_stdout, daemon=True).start()
        threading.Thread(target=self._read_stderr, daemon=True).start()
        try:
            self._initialize()
        except BackendUnavailable:
            self.close()  # it would wait on its stdin forever
            raise

    def _initialize(self) -> None:
        self.request("initialize", {"clientInfo": {"name": "trigpoint", "title": "Trigpoint",
                                                   "version": trigpoint.__version__}})
        self.notify("initialized", {})

    @property
    def alive(self) -> bool:
        return self.proc.poll() is None

    def _read_stdout(self):
        assert self.proc.stdout
        for raw in iter(self.proc.stdout.readline, b""):
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(msg, dict):
                continue
            if "method" in msg and "id" in msg:  # a request of ours to answer
                self._send(answer(msg))
            elif "id" in msg:
                with self._cv:
                    if msg["id"] in self._ignored:
                        self._ignored.discard(msg["id"])
                        continue
                    self.responses[msg["id"]] = msg
                    self._cv.notify_all()
            else:
                self.events.put(msg)
        self.events.put({"method": "_exit"})
        with self._cv:
            self._cv.notify_all()

    def _read_stderr(self):
        assert self.proc.stderr
        for raw in iter(self.proc.stderr.readline, b""):
            self.stderr_tail = (self.stderr_tail + [raw.decode("utf-8", "replace").rstrip()])[-20:]

    def _send(self, msg: dict) -> None:
        assert self.proc.stdin
        with self._write:
            self.proc.stdin.write(json.dumps(msg, ensure_ascii=False).encode() + b"\n")
            self.proc.stdin.flush()

    def notify(self, method: str, params: dict) -> None:
        self._send({"method": method, "params": params})

    def send_only(self, method: str, params: dict) -> None:
        """A request whose answer doesn't matter: don't wait for it."""
        with self._cv:
            self._next += 1
            rid = self._next
            self._ignored.add(rid)
        try:
            self._send({"id": rid, "method": method, "params": params})
        except (OSError, ValueError):  # gone, or closed by another thread
            pass  # it's gone: nothing to stop or unload

    def request(self, method: str, params: dict, timeout: float = START_TIMEOUT) -> dict:
        """The result, or BackendUnavailable with Codex's error message."""
        with self._cv:
            self._next += 1
            rid = self._next
        try:
            self._send({"id": rid, "method": method, "params": params})
        except OSError as e:
            raise BackendUnavailable(tr(f"Codex 进程退出了：{e}", f"The Codex process exited: {e}")) from e
        deadline = time.time() + timeout
        with self._cv:
            while rid not in self.responses:
                if not self.alive:
                    raise BackendUnavailable(tr("Codex 进程退出了：", "The Codex process exited: ")
                                             + " / ".join(self.stderr_tail[-3:]))
                left = deadline - time.time()
                if left <= 0:
                    raise BackendUnavailable(tr(f"Codex 没有响应 {method}", f"Codex did not answer {method}"))
                self._cv.wait(min(left, 0.5))
            msg = self.responses.pop(rid)
        if "error" in msg:
            raise BackendUnavailable(str((msg["error"] or {}).get("message") or msg["error"]))
        return msg.get("result") or {}

    def close(self) -> None:
        if self.alive:
            try:
                self.proc.stdin.close()
                self.proc.wait(3)
            except Exception:
                pass
            if self.alive:
                _end(self.proc, force=True)
                try:
                    self.proc.wait(3)
                except subprocess.TimeoutExpired:
                    pass


class CodexSession(Session):
    """One app server per session, one ephemeral thread per conversation: reset() swaps the
    thread, not the process."""

    def __init__(self, backend: CodexBackend, *, system: str, mcp: dict, cwd: Path, thinking: str | None,
                 model: str | None, user_context: bool = False):
        self.backend, self.system, self.mcp, self.cwd = backend, system, mcp, cwd
        self.user_context = user_context
        # pi's names for "no reasoning" (e.g. TRIGPOINT_AI_THINKING=off) in Codex's words
        self.thinking, self.model = {"off": "none"}.get(thinking or "", thinking), model
        self.server: AppServer | None = None
        self.thread: str | None = None
        self.answered_by: str | None = None  # the model the thread runs, as Codex reports it
        self.turn: str | None = None
        self._said = False  # a turn was started on the current thread
        self._aborted = False

    def _ensure(self) -> AppServer:
        if self.server is None or not self.server.alive:
            if self.server is not None:
                self.server.close()
            self.thread = None
            self.server = AppServer(self.backend.argv(), self.cwd, self.backend.env())
        if self.thread is None:
            servers = {MCP_NAME: self.mcp}
            if not self.user_context:
                # the user's own MCP servers stay off: only Trigpoint's tools are offered
                # (as seen from the repository, whose own Codex config may add some)
                user = self.server.request("config/read", {"cwd": str(self.cwd)}).get("config") or {}
                servers |= {name: {"enabled": False} for name in (user.get("mcp_servers") or {}) if name != MCP_NAME}
            # "on-request": a connector's tool that isn't read-only asks, and answer() lets it run;
            # with "never" it would just fail. Nothing else can ask: no shell, read-only sandbox.
            params = {"cwd": str(self.cwd), "baseInstructions": self.system, "sandbox": "read-only",
                      "approvalPolicy": "on-request", "ephemeral": True,
                      "config": {**lockdown(self.user_context), "mcp_servers": servers}}
            if self.model:
                params["model"] = self.model
            started = self.server.request("thread/start", params)
            self.thread = (started.get("thread") or {}).get("id")
            self._said = False
            self.answered_by = started.get("model") or self.model
            if not self.thread:
                raise BackendUnavailable(tr("Codex 没有开出对话", "Codex did not start a thread"))
        return self.server

    def prompt(self, message: str, timeout: float) -> Iterator[dict]:
        try:
            yield from self._prompt(message, timeout)
        finally:
            self._aborted = False
            self.turn = None

    def _prompt(self, message: str, timeout: float) -> Iterator[dict]:
        if self._aborted:
            yield {"type": "done", "aborted": True}
            return
        try:
            server = self._ensure()
            events = server.events
            while not events.empty():  # leftovers of a turn that was stopped or left unread
                if events.get_nowait().get("method") == "_exit":
                    events.put({"method": "_exit"})
                    break
            params = {"threadId": self.thread, "input": [{"type": "text", "text": message}]}
            if self.thinking:
                params["effort"] = self.thinking
            self.turn = (server.request("turn/start", params).get("turn") or {}).get("id")
            self._said = True
            if self._aborted:
                self.abort()
        except (OSError, BackendUnavailable) as e:
            yield {"type": "error", "message": tr(f"Codex 启动失败：{e}", f"Codex failed to start: {e}")}
            yield {"type": "done", "aborted": False}
            return
        deadline = time.time() + timeout
        while True:
            if self._aborted:  # the turn winds down in Codex; this thread is dropped by the next reset
                yield {"type": "done", "aborted": True}
                return
            try:
                ev = events.get(timeout=1)
            except queue.Empty:
                if time.time() > deadline:
                    self.abort()
                    yield {"type": "error", "message": tr("回答超时，已中止", "The answer timed out and was stopped")}
                    yield {"type": "done", "aborted": True}
                    return
                continue
            method, p = ev.get("method"), ev.get("params") or {}
            if method == "_exit":
                if not self._aborted:
                    tail = " / ".join(server.stderr_tail[-3:])
                    yield {"type": "error", "message": tr("Codex 意外退出", "Codex quit unexpectedly") + (f": {tail}" if tail else "")}
                yield {"type": "done", "aborted": self._aborted}
                return
            turn_id = p.get("turnId") or (p.get("turn") or {}).get("id")
            if p.get("threadId") not in (None, self.thread) or turn_id not in (None, self.turn):
                continue  # an earlier conversation's or turn's leftovers (one stopped while it ran)
            if method == "item/agentMessage/delta":
                yield {"type": "text_delta", "delta": p.get("delta", "")}
            elif method in ("item/started", "item/completed"):
                item = p.get("item") or {}
                if item.get("type") != "mcpToolCall":
                    continue
                # Trigpoint's tools by their own name; a connector's as mcp__<server>__<tool>, as
                # the other agents name them
                name = item.get("tool", "") if item.get("server") in (None, MCP_NAME) \
                    else f"mcp__{item['server']}__{item.get('tool', '')}"
                if method == "item/started":
                    yield {"type": "tool", "id": item.get("id"), "name": name,
                           "input": item.get("arguments") if isinstance(item.get("arguments"), dict) else {}}
                else:
                    yield {"type": "tool_end", "id": item.get("id"), "name": name,
                           "ok": item.get("status") == "completed" and not item.get("error"), "answer": None}
            elif method == "thread/tokenUsage/updated":
                last = (p.get("tokenUsage") or {}).get("last") or {}
                yield {"type": "usage", "input_tokens": int(last.get("inputTokens") or 0),
                       "output_tokens": int(last.get("outputTokens") or 0),
                       **({"model": self.answered_by} if self.answered_by else {})}
            elif method == "error":
                err = p.get("error") or {}
                if p.get("willRetry"):
                    yield {"type": "status", "text": tr("模型调用失败，正在重试：", "The model call failed, retrying: ")
                           + str(err.get("message") or "")}
                else:
                    yield {"type": "error", "message": str(err.get("message") or tr("模型调用出错", "The model call failed"))}
            elif method == "turn/completed":
                turn = p.get("turn") or {}
                if turn.get("status") == "failed":
                    err = turn.get("error") or {}
                    yield {"type": "error", "message": str(err.get("message") or tr("模型调用出错", "The model call failed"))}
                yield {"type": "done", "aborted": turn.get("status") == "interrupted" or self._aborted}
                return

    def holds_context(self) -> bool:
        return self.server is not None and self.server.alive and self.thread is not None and self._said

    def reset(self) -> None:
        # a stop that came meanwhile stays for the next prompt (prompt() clears it when that ends)
        server, thread, self.thread = self.server, self.thread, None
        if server is not None and server.alive and thread:
            server.send_only("thread/unsubscribe", {"threadId": thread})  # unloads it

    def abort(self) -> None:
        self._aborted = True
        server, thread, turn = self.server, self.thread, self.turn
        if server is not None and server.alive and thread and turn:
            # not waited for: Codex answers once the turn has wound down, which can take a tool
            # call's time (the MCP server holds an accepted submit for a while)
            server.send_only("turn/interrupt", {"threadId": thread, "turnId": turn})

    def close(self) -> None:
        server, self.server, self.thread = self.server, None, None  # taken first: two threads may close it
        if server is not None:
            server.close()


class CodexBackend(Backend):
    name = "codex"
    label = "Codex"
    submit_checked_like_trigpoint = True  # mcp_server.py checks with agent_tools.validate
    usage_right_after_tool_call = False  # Codex reports tokens once the tool call is over
    efforts = ("none", "minimal", "low", "medium", "high", "xhigh", "max")  # each model lists its own
    default_effort = ""  # the model's own default

    def __init__(self):
        self._probe_cache: tuple[float, dict] | None = None
        self._probe_lock = threading.Lock()
        self._auth_gen = 0  # bumped by forget_auth: a probe started before it must not be cached

    def ready(self) -> bool:
        return codex_path() is not None

    def runtime_snapshot(self) -> dict:
        path = codex_path()
        return {"state": "ready" if path else "error", "node": None, "pi": None, "codex": path,
                "detail": "" if path else tr("没找到 codex 命令：先安装 Codex（brew install --cask codex，"
                                              "或 npm i -g @openai/codex），或用 TRIGPOINT_CODEX 指定路径",
                                              "No codex command: install Codex (brew install --cask codex, "
                                              "or npm i -g @openai/codex), or set its path in TRIGPOINT_CODEX")}

    def argv(self) -> list[str]:
        return [codex_path() or "codex", "app-server"]

    def env(self) -> dict:
        return dict(os.environ)

    # -- what Codex says about the account ------------------------------------------
    def _probe(self) -> dict:
        """``{"logged_in", "models", "error"}`` from a short-lived app server. Only the first call
        (or the first after :meth:`forget_auth`) waits for it; later ones get the last answer and
        refresh it in the background once it is old, so the page's status polls never wait."""
        cached = self._probe_cache
        if cached:
            if time.time() - cached[0] >= PROBE_TTL and self._probe_lock.acquire(blocking=False):
                def run():
                    try:
                        self._run_probe()
                    finally:
                        self._probe_lock.release()
                threading.Thread(target=run, daemon=True, name="trigpoint-codex-probe").start()
            return cached[1]
        with self._probe_lock:
            return self._probe_cache[1] if self._probe_cache else self._run_probe()

    def _run_probe(self) -> dict:
        gen = self._auth_gen
        result = {"logged_in": False, "models": [], "error": ""}
        server = None
        try:
            server = AppServer(self.argv(), Path.home(), self.env())
            account = server.request("account/read", {"refreshToken": False})
            result["logged_in"] = account.get("account") is not None or not account.get("requiresOpenaiAuth")
            if result["logged_in"]:
                result["models"] = [m for m in server.request("model/list", {}).get("data") or []
                                    if isinstance(m, dict) and m.get("id") and not m.get("hidden")]
        except (OSError, BackendUnavailable) as e:
            result["error"] = tr(f"Codex 启动失败：{e}", f"Codex failed to start: {e}")
        finally:
            if server is not None:
                server.close()
        if gen != self._auth_gen:  # "I've signed in" came while this ran: its answer may be stale
            return self._run_probe()
        self._probe_cache = (time.time(), result)
        return result

    def forget_auth(self) -> None:
        self._auth_gen += 1
        self._probe_cache = None

    def has_credentials(self) -> bool:
        return self.ready() and self._probe()["logged_in"]

    def login_hint(self) -> str:
        if self.ready() and self._probe()["error"]:
            return self._probe()["error"]
        return tr("Codex 还没有登录：在终端运行 codex login（用 ChatGPT 账号或 API key）。",
                  "Codex is not signed in: run codex login in a terminal (with a ChatGPT account or an API key).")

    def default_model(self) -> str | None:
        default = next((m for m in self._probe()["models"] if m.get("isDefault")), None) if self.ready() else None
        return default["id"] if default else None

    def effort(self) -> str | None:
        return config.agent_pick(self.name)["effort"] or None  # Codex checks it against the model

    def catalog(self) -> dict:
        models = []
        for m in self._probe()["models"] if self.ready() else []:
            efforts = [e.get("reasoningEffort") for e in m.get("supportedReasoningEfforts") or []
                       if isinstance(e, dict) and e.get("reasoningEffort")]
            models.append({"id": m["id"], "label": m.get("displayName") or m["id"], "efforts": efforts,
                           "default_effort": m.get("defaultReasoningEffort") or ""})
        return {"models": models, "efforts": list(self.efforts), "default_effort": ""}

    def open_session(self, *, system: str, tools: list[str], cwd: Path, thinking: str | None = None,
                     model: str | None = None, callback: tuple[str, str] | None = None,
                     user_context: bool = False) -> CodexSession:
        if not self.ready():
            raise BackendUnavailable(self.runtime_snapshot()["detail"])
        d = session_dir()
        if not user_context:
            cwd = d / "cwd"
            cwd.mkdir()  # an empty working dir: nothing of the analysed repo's auto-loads
        server_env = {"TRIGPOINT_TOOL_SPECS": str(agent_tools.write_specs(tools, d)),
                      # just trigpoint's: sys.path may hold the analysed repo (see claude_code.py)
                      "PYTHONPATH": str(Path(trigpoint.__file__).resolve().parent.parent)}
        if callback:
            server_env["TRIGPOINT_URL"], server_env["TRIGPOINT_TOKEN"] = callback
        mcp = {"command": sys.executable, "args": ["-m", "trigpoint.mcp_server"], "env": server_env}
        return remove_with(CodexSession(self, system=system, mcp=mcp, cwd=cwd, thinking=thinking or self.effort(),
                                        model=model or self.chosen_model(), user_context=user_context), d)

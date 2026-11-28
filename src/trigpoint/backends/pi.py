"""The pi backend (https://pi.dev), driven over ``pi --mode rpc``.

pi gets only Trigpoint's tools, through a small pi extension; its own tools
(bash, edit, write, read), context files, skills, MCP servers and any project
config inside the analysed repo are switched off. The model and provider are
pi's (``TRIGPOINT_MODEL``, a ``provider/id`` pattern), so anything pi supports
works, GLM included.
"""
from __future__ import annotations

import json
import os
import queue
import secrets
import subprocess
import threading
import time
from collections.abc import Iterator
from importlib import resources
from pathlib import Path

from trigpoint import agent_tools, config
from trigpoint.backends import Backend, BackendUnavailable, Session, remove_with, session_dir
from trigpoint.runtime import Runtime


class PiProcess:
    """One ``pi --mode rpc`` child: JSONL commands on stdin, records on stdout."""

    def __init__(self, argv: list[str], cwd: Path, env: dict):
        self.proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.events: queue.Queue = queue.Queue()
        self.responses: dict[str, dict] = {}
        self._cv = threading.Condition()
        self._write = threading.Lock()
        self.stderr_tail: list[str] = []
        threading.Thread(target=self._read_stdout, daemon=True).start()
        threading.Thread(target=self._read_stderr, daemon=True).start()

    def _read_stdout(self):
        assert self.proc.stdout
        # readline() on a binary pipe splits on b"\n" only, as pi's framing requires.
        for raw in iter(self.proc.stdout.readline, b""):
            try:
                rec = json.loads(raw)
            except ValueError:
                continue
            if rec.get("type") == "response" and rec.get("id"):
                with self._cv:
                    self.responses[rec["id"]] = rec
                    self._cv.notify_all()
            else:
                self.events.put(rec)
        self.events.put({"type": "_exit"})

    def _read_stderr(self):
        assert self.proc.stderr
        for raw in iter(self.proc.stderr.readline, b""):
            self.stderr_tail = (self.stderr_tail + [raw.decode("utf-8", "replace").rstrip()])[-20:]

    @property
    def alive(self) -> bool:
        return self.proc.poll() is None

    def send(self, cmd: dict, timeout: float = 30) -> dict:
        cid = cmd.setdefault("id", secrets.token_hex(6))
        assert self.proc.stdin
        with self._write:
            self.proc.stdin.write(json.dumps(cmd, ensure_ascii=False).encode() + b"\n")
            self.proc.stdin.flush()
        deadline = time.time() + timeout
        with self._cv:
            while cid not in self.responses:
                if not self.alive:
                    raise BackendUnavailable("pi 进程退出了：" + " / ".join(self.stderr_tail[-3:]))
                left = deadline - time.time()
                if left <= 0:
                    raise BackendUnavailable(f"pi 没有响应 {cmd['type']}")
                self._cv.wait(min(left, 0.5))
            return self.responses.pop(cid)

    def close(self):
        if self.alive:
            try:
                self.proc.stdin.close()  # orderly shutdown
                self.proc.wait(5)
            except Exception:
                self.proc.terminate()

    def kill(self):
        if self.alive:
            self.proc.kill()


class PiSession(Session):
    def __init__(self, backend: PiBackend, argv: list[str], cwd: Path, env: dict):
        self.backend = backend
        self.argv, self.cwd, self.env = argv, cwd, env
        self.proc: PiProcess | None = None
        self.key: str | None = None  # the Anthropic key the running process was started with
        self._dirty = False
        self._stop = False  # abort() was called for the current (or next) prompt

    def _ensure(self) -> PiProcess:
        key = config.api_key()
        if self.proc is not None and self.proc.alive and key != self.key:
            self.proc.close()  # key changed (page or `trigpoint set-key`): restart with the new one
            self.proc = None
        if self.proc is None or not self.proc.alive:
            if self.proc is not None:
                self.proc.close()
            self.key = key
            env = dict(self.env)
            env.pop("ANTHROPIC_API_KEY", None)  # the env was captured earlier: use the key as it is now
            if key:
                env["ANTHROPIC_API_KEY"] = key
            self.proc = PiProcess(self.argv, self.cwd, env)
            self.proc.send({"type": "get_state"}, timeout=60)  # waits until pi is up
            self._dirty = False
        return self.proc

    def prompt(self, message: str, timeout: float) -> Iterator[dict]:
        try:
            yield from self._prompt(message, timeout)
        finally:
            self._stop = False  # an abort is for this prompt (or the one about to start), not later ones

    def _prompt(self, message: str, timeout: float) -> Iterator[dict]:
        try:
            pi = self._ensure()
        except BackendUnavailable as e:
            yield {"type": "error", "message": str(e)}
            yield {"type": "done", "aborted": False}
            return
        while not pi.events.empty():  # leftovers from an earlier run
            pi.events.get_nowait()
        if self._stop:  # stopped while pi was starting: pi's own abort only stops a running prompt
            yield {"type": "done", "aborted": True}
            return
        self._dirty = True
        try:
            resp = pi.send({"type": "prompt", "message": message})
        except BackendUnavailable as e:
            yield {"type": "error", "message": str(e)}
            yield {"type": "done", "aborted": False}
            return
        if self._stop:
            self.abort()  # stopped while the prompt was on its way: now there is a run to abort
        if not resp.get("success"):
            yield {"type": "error", "message": resp.get("error", "pi 拒绝了这个请求")}
            yield {"type": "done", "aborted": False}
            return
        if (resp.get("data") or {}).get("disposition") == "handled":
            yield {"type": "done", "aborted": False}
            return
        deadline = time.time() + timeout
        last_error = None  # pi retries some failures itself; report only the final one
        while True:
            try:
                ev = pi.events.get(timeout=1)
            except queue.Empty:
                if time.time() > deadline:
                    self.abort()
                    yield {"type": "error", "message": "回答超时，已中止"}
                    yield {"type": "done", "aborted": True}
                    return
                continue
            t = ev.get("type")
            if t == "_exit":
                yield {"type": "error", "message": "pi 进程意外退出：" + " / ".join(pi.stderr_tail[-3:])}
                yield {"type": "done", "aborted": True}
                return
            if t == "message_update":
                a = ev.get("assistantMessageEvent") or {}
                if a.get("type") == "text_delta":
                    last_error = None
                    yield {"type": "text_delta", "delta": a.get("delta", "")}
            elif t == "tool_execution_start":
                yield {"type": "tool", "id": ev.get("toolCallId"), "name": ev.get("toolName"),
                       "input": ev.get("args") or {}}
            elif t == "tool_execution_end":
                details = (ev.get("result") or {}).get("details") if isinstance(ev.get("result"), dict) else None
                answer = details.get("answer") if isinstance(details, dict) else None
                yield {"type": "tool_end", "id": ev.get("toolCallId"), "name": ev.get("toolName"),
                       "ok": not ev.get("isError"), "answer": answer if isinstance(answer, dict) else None}
            elif t == "message_end":
                m = ev.get("message") or {}
                if m.get("role") == "assistant":
                    u = m.get("usage") or {}
                    inp = int(u.get("input") or 0) + int(u.get("cacheRead") or 0) + int(u.get("cacheWrite") or 0)
                    out = int(u.get("output") or 0)
                    cost = (u.get("cost") or {}).get("total")
                    if inp or out or cost:  # an aborted turn ends with an empty message: no request
                        yield {"type": "usage", "model": m.get("model") or self.backend.model(),
                               "input_tokens": inp, "output_tokens": out,
                               "cost_usd": float(cost) if cost else None}
                    if m.get("stopReason") == "error":
                        last_error = m.get("errorMessage") or "模型调用出错"
            elif t == "auto_retry_start":
                yield {"type": "status", "text": f"模型调用失败，正在重试（{ev.get('attempt')}/{ev.get('maxAttempts')}）"}
            elif t == "agent_settled":
                if last_error:
                    yield {"type": "error", "message": last_error}
                yield {"type": "done", "aborted": bool(ev.get("aborted"))}
                return

    def reset(self) -> None:
        if self.proc is not None and self.proc.alive and self._dirty:
            try:
                self.proc.send({"type": "new_session"})
                self._dirty = False
            except BackendUnavailable:
                self.proc.kill()

    def abort(self) -> None:
        self._stop = True
        pi = self.proc
        if pi is not None and pi.alive:
            try:
                pi.send({"type": "abort"}, timeout=5)
            except BackendUnavailable:
                pi.kill()

    def close(self) -> None:
        if self.proc is not None:
            self.proc.close()
            self.proc = None

    def kill(self) -> None:
        if self.proc is not None:
            self.proc.kill()


class PiBackend(Backend):
    name = "pi"
    label = "pi"

    def __init__(self, runtime: Runtime | None = None):
        self.runtime = runtime or Runtime()
        self._auth_cache: tuple[float, str, bool] | None = None

    def ready(self) -> bool:
        return self.runtime.state == "ready"

    def prepare_async(self) -> None:
        self.runtime.prepare_async()

    def preparing(self) -> bool:
        return self.runtime.state in ("idle", "preparing")

    def runtime_snapshot(self) -> dict:
        return self.runtime.snapshot()

    def model(self) -> str:
        return config.model()

    def agent_dir(self) -> Path:
        # pi's own config/credentials dir. Isolated by default so the user's
        # global pi extensions never load here; point it at ~/.pi/agent to
        # reuse `pi auth login` credentials.
        d = Path(os.environ.get("TRIGPOINT_PI_AGENT_DIR") or config.home() / "pi-agent")
        d.mkdir(parents=True, exist_ok=True)
        return d

    def base_env(self) -> dict:
        env = {**os.environ, "PI_SKIP_VERSION_CHECK": "1"}
        key = config.api_key()
        if key:
            env["ANTHROPIC_API_KEY"] = key
        if self.runtime.node:
            env["PATH"] = f"{Path(self.runtime.node).parent}{os.pathsep}{env.get('PATH', '')}"
        return env

    def has_credentials(self) -> bool:
        if config.api_key():
            return True
        if not self.ready():
            return False
        model = self.model()
        if self._auth_cache and time.time() - self._auth_cache[0] < 30 and self._auth_cache[1] == model:
            return self._auth_cache[2]
        try:
            r = subprocess.run([str(self.runtime.node), str(self.runtime.cli), "--agent-dir", str(self.agent_dir()),
                                "auth", "check", "--model", model, "--json"],
                               capture_output=True, text=True, timeout=20, env=self.base_env())
            ok = r.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            ok = False
        self._auth_cache = (time.time(), model, ok)
        return ok

    def forget_auth(self) -> None:
        self._auth_cache = None

    def argv(self, *, system_file: Path, tools: list[str], thinking: str, model: str | None) -> list[str]:
        ext = Path(str(resources.files("trigpoint").joinpath("pi_ext/trigpoint_tools.js")))
        return [
            str(self.runtime.node), str(self.runtime.cli),
            "--mode", "rpc", "--no-session",
            "--agent-dir", str(self.agent_dir()),
            "--model", model or self.model(), "--thinking", thinking,
            "--no-extensions", "--extension", str(ext), "--no-mcp",
            "--no-skills", "--no-prompt-templates", "--no-themes", "--no-context-files",
            "--no-approve",  # ignore any .pi/ config shipped inside the analysed repo
            "--tools", ",".join(tools),
            "--append-system-prompt", str(system_file),
        ]

    def open_session(self, *, system: str, tools: list[str], cwd: Path, thinking: str = "medium",
                     model: str | None = None, callback: tuple[str, str] | None = None) -> PiSession:
        if not self.ready():
            raise BackendUnavailable(f"pi 运行环境还没准备好：{self.runtime.detail or self.runtime.state}")
        d = session_dir()
        system_file = d / "system.md"
        system_file.write_text(system, encoding="utf-8")
        env = self.base_env()
        env["TRIGPOINT_TOOL_SPECS"] = str(agent_tools.write_specs(tools, d))
        if callback:
            env["TRIGPOINT_URL"], env["TRIGPOINT_TOKEN"] = callback
        return remove_with(PiSession(self, self.argv(system_file=system_file, tools=tools, thinking=thinking,
                                                     model=model), cwd, env), d)

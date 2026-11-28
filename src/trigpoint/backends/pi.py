"""The pi backend (https://pi.dev), driven over ``pi --mode rpc``.

pi gets only Trigpoint's tools, through a small pi extension; its own tools
(bash, edit, write, read), context files, skills, MCP servers and any project
config inside the analysed repo are switched off.

Like Claude Code, it runs with the user's own pi setup: their pi binary when
there is one (see :mod:`trigpoint.runtime`), their config dir (``~/.pi/agent``,
or ``PI_CODING_AGENT_DIR``), their logins and their default model. Trigpoint
only picks a model when told to (``TRIGPOINT_MODEL``, a ``provider/id``
pattern) or when pi has none of its own and the user gave Trigpoint an
Anthropic key.
"""
from __future__ import annotations

import json
import os
import queue
import secrets
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from importlib import resources
from pathlib import Path

from trigpoint import agent_tools, config
from trigpoint.backends import Backend, BackendUnavailable, Session, remove_with, session_dir
from trigpoint.runtime import Runtime, RuntimeSetupError

# when pi has no default of its own and the user gave Trigpoint an Anthropic key
FALLBACK_MODEL = "anthropic/claude-opus-5-5"
PROBE_TIMEOUT = 30.0  # seconds for each of the probe's pi calls
# Trigpoint's lockdown, shared by sessions and the probe so both resolve the same model.
# Verified end to end (tests/test_pi_e2e.py) against the bundled pi; a local pi older than that
# is trusted to honour the same flags, which all exist since 1.1.
LOCKDOWN = ["--no-extensions", "--no-mcp", "--no-skills", "--no-prompt-templates", "--no-themes",
            "--no-context-files",
            "--no-approve"]  # ignore any .pi/ config shipped inside the analysed repo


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
    def __init__(self, backend: PiBackend, make_argv: Callable[[], list[str]], cwd: Path, env: dict):
        self.backend = backend
        # built afresh for every pi start: which --model it gets depends on the key and on the
        # user's pi settings, both of which can change while Trigpoint runs
        self.make_argv, self.cwd, self.env = make_argv, cwd, env
        self.argv: list[str] = []  # what the running process was started with
        self.proc: PiProcess | None = None
        self.key: str | None = None  # the Anthropic key the running process was started with
        self._dirty = False
        self._stop = False  # abort() was called for the current (or next) prompt

    def _ensure(self) -> PiProcess:
        key = config.api_key()
        argv = self.make_argv()
        if self.proc is not None and self.proc.alive and (key != self.key or argv != self.argv):
            # key changed (page or `trigpoint set-key`), or with it the model: restart with the new ones
            self.proc.close()
            self.proc = None
        if self.proc is None or not self.proc.alive:
            if self.proc is not None:
                self.proc.close()
            self.key = key
            env = dict(self.env)
            env.pop("ANTHROPIC_API_KEY", None)  # the env was captured earlier: use the key as it is now
            if key:
                env["ANTHROPIC_API_KEY"] = key
            self.argv = argv
            self.proc = PiProcess(argv, self.cwd, env)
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
        self._auth_cache: tuple[float, tuple, tuple[str | None, bool]] | None = None
        self._probe_lock = threading.Lock()
        self._auth_gen = 0  # bumped by forget_auth: a probe started before it must not be cached
        self.probe_error = ""  # why the last probe got no answer from pi at all

    def ready(self) -> bool:
        return self.runtime.state == "ready"

    def prepare_async(self) -> None:
        self.runtime.prepare_async()
        if self.ready() and self._auth_cache is None:
            self._refresh_async(self._probe_key())  # ask pi now, while the index is built

    def preparing(self) -> bool:
        return self.runtime.state in ("idle", "preparing")

    def runtime_snapshot(self) -> dict:
        return self.runtime.snapshot()

    def agent_dir(self) -> Path | None:
        """An explicit pi config dir for Trigpoint (``TRIGPOINT_PI_AGENT_DIR``); by default
        none, so pi uses the user's own (``PI_CODING_AGENT_DIR`` or ``~/.pi/agent``)."""
        d = os.environ.get("TRIGPOINT_PI_AGENT_DIR")
        return Path(d).expanduser() if d else None

    def _config_dir(self) -> Path:
        return self.agent_dir() or Path(os.environ.get("PI_CODING_AGENT_DIR") or "~/.pi/agent").expanduser()

    def pi_default_model(self) -> str | None:
        """The default model in the user's pi settings, if they saved one."""
        try:
            cfg = json.loads((self._config_dir() / "settings.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(cfg, dict) or not isinstance(cfg.get("defaultModel"), str) or not cfg["defaultModel"]:
            return None
        provider = cfg.get("defaultProvider")
        return f"{provider}/{cfg['defaultModel']}" if isinstance(provider, str) and provider else cfg["defaultModel"]

    def launch_model(self) -> str | None:
        """The ``--model`` Trigpoint passes, or None to let pi use its own default."""
        explicit = config.model()
        if explicit:
            return explicit
        if self.pi_default_model() is None and config.api_key():
            return FALLBACK_MODEL  # pi would pick something itself, but the key the user gave us is Anthropic's
        return None

    def _probe_key(self) -> tuple:
        return (self.launch_model(), config.api_key(), str(self.agent_dir()), tuple(self._command_or_none()))

    def _probe(self) -> tuple[str | None, bool]:
        """(the model pi will use, whether it has working credentials for it).

        Asks pi itself, started the way sessions are, so it sees the same config,
        logins and environment. That takes two pi launches, so the answer is cached
        and, once there is one, refreshed in the background: status requests (the
        page polls them, and a second `trigpoint` checks with a short timeout
        whether one is already running) never wait for pi. Only the first call, or
        the first after :meth:`forget_auth`, does."""
        key = self._probe_key()
        cached = self._auth_cache
        if cached and cached[1] == key:
            # a working login stays good for a while; a missing one is re-checked sooner
            if time.time() - cached[0] >= (30 if cached[2][1] else 10):
                self._refresh_async(key)
            return cached[2]
        with self._probe_lock:  # nothing usable cached: wait, but only one probe at a time
            cached = self._auth_cache
            if cached and cached[1] == key:
                return cached[2]
            return self._run_probe(key)

    def _refresh_async(self, key: tuple) -> None:
        if not self._probe_lock.acquire(blocking=False):
            return  # one already running
        def run():
            try:
                self._run_probe(key)
            finally:
                self._probe_lock.release()
        threading.Thread(target=run, daemon=True, name="trigpoint-pi-probe").start()

    def _run_probe(self, key: tuple) -> tuple[str | None, bool]:
        gen = self._auth_gen
        result: tuple[str | None, bool] = (None, False)
        error = ""
        try:
            cmd, env = self.runtime.command(), self.base_env()
            launch = self.launch_model()
            r = subprocess.run([*cmd, "--mode", "rpc", "--no-session", *LOCKDOWN,
                                *(["--model", launch] if launch else [])],
                               input=b'{"type":"get_state","id":"probe"}\n', capture_output=True,
                               timeout=PROBE_TIMEOUT, env=env, cwd=config.home())
            model, answered = None, False
            for line in r.stdout.splitlines():
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(rec, dict) or rec.get("id") != "probe":
                    continue
                answered = True
                m = (rec.get("data") or {}).get("model")
                if isinstance(m, dict) and m.get("id") and m.get("provider") not in (None, "", "unknown"):
                    model = f"{m['provider']}/{m['id']}"
            if not answered:  # not pi after all, or it could not start: say why instead of "log in"
                tail = (r.stderr or r.stdout or b"").decode("utf-8", "replace").strip().splitlines()[-3:]
                error = f"{' '.join(cmd)} 没有按 pi 的方式回应" + (f"：{' / '.join(tail)}" if tail else "")
            if model:
                a = subprocess.run([*cmd, "auth", "check", "--model", model, "--json"], stdin=subprocess.DEVNULL,
                                   capture_output=True, timeout=PROBE_TIMEOUT, env=env, cwd=config.home())
                result = (model, a.returncode == 0)
        except subprocess.TimeoutExpired:
            error = f"pi {PROBE_TIMEOUT:g} 秒内没有回应"
        except (OSError, RuntimeSetupError) as e:
            error = f"pi 启动失败：{e}"
        if gen != self._auth_gen:  # "I've logged in" came while this ran: its answer may be stale
            return self._run_probe(key)
        self.probe_error = error
        self._auth_cache = (time.time(), key, result)
        return result

    def _command_or_none(self) -> list[str]:
        try:
            return self.runtime.command()
        except RuntimeSetupError:
            return []

    def model(self) -> str:
        if self.ready():
            model, _ = self._probe()
            if model:
                return model
        return self.launch_model() or self.pi_default_model() or "pi 默认模型"

    def base_env(self) -> dict:
        env = {**os.environ, "PI_SKIP_VERSION_CHECK": "1"}
        key = config.api_key()
        if key:
            env["ANTHROPIC_API_KEY"] = key
        d = self.agent_dir()
        if d:  # the env form, not --agent-dir: that flag only exists since pi 1.7
            env["PI_CODING_AGENT_DIR"] = str(d)
        if self.runtime.node and not self.runtime.local:
            env["PATH"] = f"{Path(self.runtime.node).parent}{os.pathsep}{env.get('PATH', '')}"
        return env

    def has_credentials(self) -> bool:
        if not self.ready():
            return bool(config.api_key())
        return self._probe()[1]

    def forget_auth(self) -> None:
        self._auth_gen += 1
        self._auth_cache = None

    def login_hint(self) -> str:
        if self.probe_error:
            return self.probe_error + "。可以用 TRIGPOINT_PI 指定 pi 的路径，或设 TRIGPOINT_PI=bundled 用内置的 pi。"
        default = self.pi_default_model()
        if default and config.api_key() and not config.model() and not default.startswith("anthropic/"):
            return (f"pi 的默认模型是 {default}，但 pi 还没有它的登录；Trigpoint 里存的 Anthropic key 用不到它。"
                    "在终端运行 pi 输入 /login 登录，或设 TRIGPOINT_MODEL=anthropic/claude-opus-5-5 改用这个 key。")
        return ("pi 还没有能用的模型：在终端运行 pi，输入 /login 登录一个模型服务商"
                "（或运行 pi auth login <服务商>），也可以在这里填一个 Anthropic API key。")

    def argv(self, *, system_file: Path, tools: list[str], thinking: str, model: str | None) -> list[str]:
        ext = Path(str(resources.files("trigpoint").joinpath("pi_ext/trigpoint_tools.js")))
        model = model or self.launch_model()
        return [
            *self.runtime.command(),
            "--mode", "rpc", "--no-session",
            *(["--model", model] if model else []), "--thinking", thinking,
            *LOCKDOWN, "--extension", str(ext),
            "--tools", ",".join(tools),
            # the whole system prompt: pi's coding-assistant one (or the user's own SYSTEM.md
            # replacing it) is about shells and editing files, which these sessions don't have;
            # an explicit, empty append keeps the user's APPEND_SYSTEM.md out too
            "--system-prompt", str(system_file), "--append-system-prompt", "",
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
        return remove_with(PiSession(self, lambda: self.argv(system_file=system_file, tools=tools,
                                                             thinking=thinking, model=model), cwd, env), d)

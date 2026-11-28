"""The code-reading agent: pi (https://pi.dev) driven over its RPC mode.

Trigpoint starts one long-lived ``pi --mode rpc`` child per server. pi gets
*only* Trigpoint's read-only tools (search, symbol source, file ranges inside
the repo, grep, module dependencies) through a small pi extension that calls
back into this server. pi's own tools (bash, edit, write, read) are disabled,
as are its context files, skills, MCP servers and project-local config, so
what reaches the model is exactly: the question, our system prompt, and what
those tools return. The UI lists every tool call.
"""
from __future__ import annotations

import json
import os
import queue
import re
import secrets
import subprocess
import tempfile
import threading
import time
from collections.abc import Iterator
from importlib import resources
from pathlib import Path

from trigpoint import config, graph
from trigpoint.indexer.discover import iter_source_files
from trigpoint.indexer.store import IndexStore
from trigpoint.runtime import Runtime

MAX_SOURCE_LINES = 400
RUN_TIMEOUT = 15 * 60

WHAT_IS_SENT = (
    "问答由 pi agent 驱动，使用你自己的模型 API key，会把以下内容发给模型服务商："
    "你的问题；agent 通过只读工具读取的内容（符号名、调用关系、它主动打开的函数/类源码、"
    "仓库内文件片段和搜索结果，每次最多 400 行）。不会整体上传仓库，agent 不能执行命令或改文件，"
    "每次工具调用都会在界面上列出。"
)

RUNTIME_NOTE = (
    "pi 需要 Node.js ≥ 22.19。如果电脑上没有合适的 Node，Trigpoint 会从 nodejs.org 下载官方便携版"
    "（校验 SHA256），并按锁定版本安装 pi，全部放在 ~/.trigpoint/runtime，约 200 MB，只需一次。"
)

SYSTEM = """You are Trigpoint's code-reading agent. You help a developer understand one \
repository (Python, JavaScript, TypeScript, C and/or C++) through a code map. You can only read; you cannot run commands or change files.
- Use the tp_* tools before answering, and ground every claim in what they return.
- Edges have tiers. "resolved" edges are proven by static analysis; "ambiguous" edges are \
name-matched candidates and may be wrong; "inferred" edges were guessed by Trigpoint's AI layer \
(their `evidence` gives the code line and reason) and may also be wrong: always say so when you use one. \
Say which tier a relationship comes from. If you \
conclude something the static edges do not show, label it clearly as your inference.
- Refer to code by its symbol id in backticks so the UI can link it: Python ids are dotted \
(`pkg.module.Class.method`); JS/TS ids are the file path plus `#` (`src/api/client.ts#Client.get`); C/C++ ids are the file path \
plus `#` and the C++ qualified name (`src/point.cpp#geo::Point::norm`).
- Be concise. Answer in the language the user writes in.

Repository overview:
{overview}"""

TOOL_NAMES = ["tp_search_symbols", "tp_get_symbol", "tp_read_file", "tp_grep", "tp_module_dependencies"]


class AgentUnavailable(RuntimeError):
    pass


# --------------------------------------------------------------------------- #
# tools (executed here, called by the pi extension over HTTP)
# --------------------------------------------------------------------------- #

class Tools:
    def __init__(self, store: IndexStore, root: Path):
        self.store = store
        self.root = root

    def call(self, name: str, args: dict) -> str:
        fn = getattr(self, name.removeprefix("tp_"), None)
        if name not in TOOL_NAMES or fn is None:
            return json.dumps({"error": f"unknown tool {name}"})
        try:
            return fn(**args)
        except TypeError as e:
            return json.dumps({"error": f"bad arguments: {e}"})

    def search_symbols(self, query: str, limit: int = 20) -> str:
        return json.dumps(graph.search(self.store, query, limit=min(int(limit), 50)), ensure_ascii=False)

    def get_symbol(self, qualname: str) -> str:
        d = graph.symbol_detail(self.store, self.root, qualname)
        if d is None:
            return json.dumps({"error": f"no symbol named {qualname}; try tp_search_symbols"})
        lines = d["code"].splitlines()
        if len(lines) > MAX_SOURCE_LINES:
            d["code"] = "\n".join(lines[:MAX_SOURCE_LINES])
            d["code_note"] = (f"source truncated to the first {MAX_SOURCE_LINES} of {len(lines)} lines; "
                              "use tp_read_file for the rest")
        return json.dumps(d, ensure_ascii=False)

    def read_file(self, path: str, start_line: int = 1, end_line: int | None = None) -> str:
        path = path.lstrip("@")
        start_line = max(1, int(start_line))
        end_line = int(end_line) if end_line else start_line + 199
        end_line = min(end_line, start_line + MAX_SOURCE_LINES - 1)
        try:
            text = graph.read_source(self.root, path, start_line, end_line)
        except (OSError, ValueError) as e:
            return json.dumps({"error": str(e)})
        return json.dumps({"path": path, "start_line": start_line, "end_line": end_line, "text": text},
                          ensure_ascii=False)

    def grep(self, pattern: str, limit: int = 50) -> str:
        limit = min(int(limit), 200)
        try:
            rx = re.compile(pattern)
        except re.error:
            rx = re.compile(re.escape(pattern))
        hits = []
        for p, _ in iter_source_files(self.root):
            try:
                text = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for i, line in enumerate(text.splitlines(), 1):
                if rx.search(line):
                    hits.append({"path": p.relative_to(self.root).as_posix(), "line": i, "text": line.strip()[:300]})
                    if len(hits) >= limit:
                        return json.dumps({"matches": hits, "truncated": True}, ensure_ascii=False)
        return json.dumps({"matches": hits, "truncated": False}, ensure_ascii=False)

    def module_dependencies(self, module: str) -> str:
        ov = graph.overview(self.store)
        return json.dumps({"depends_on": [e for e in ov["edges"] if e["source"] == module],
                           "used_by": [e for e in ov["edges"] if e["target"] == module]}, ensure_ascii=False)

    def overview_text(self) -> str:
        s = self.store.summary()
        mods = self.store.query("SELECT id, doc FROM symbols WHERE kind='module' ORDER BY id LIMIT 300")
        notes = self.store.ai_notes()
        lines = [f"counts: {s['counts']}, call-edge coverage (resolved share): {s['coverage']}"]
        for m in mods:
            # sent with every turn: keep the AI part to a short first sentence
            ai_sum = _first_sentence(notes[m["id"]]["summary"]) if m["id"] in notes else ""
            lines.append(f"- {m['id']}" + (f": {m['doc']}" if m["doc"] else "") + (f" [AI summary: {ai_sum}]" if ai_sum else ""))
        return "\n".join(lines)


def _first_sentence(text: str, limit: int = 160) -> str:
    text = text.strip()
    for i, ch in enumerate(text):
        if ch in "。！？" or (ch in ".!?" and (i + 1 == len(text) or text[i + 1] == " ")):
            text = text[:i + 1]
            break
    return text[:limit]


# --------------------------------------------------------------------------- #
# pi RPC child
# --------------------------------------------------------------------------- #

class PiProcess:
    """One ``pi --mode rpc`` child: JSONL commands on stdin, records on stdout."""

    def __init__(self, argv: list[str], cwd: Path, env: dict):
        self.proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.events: queue.Queue = queue.Queue()
        self.responses: dict[str, dict] = {}
        self._cv = threading.Condition()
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
        self.proc.stdin.write(json.dumps(cmd, ensure_ascii=False).encode() + b"\n")
        self.proc.stdin.flush()
        deadline = time.time() + timeout
        with self._cv:
            while cid not in self.responses:
                if not self.alive:
                    raise AgentUnavailable("pi 进程退出了：" + " / ".join(self.stderr_tail[-3:]))
                left = deadline - time.time()
                if left <= 0:
                    raise AgentUnavailable(f"pi 没有响应 {cmd['type']}")
                self._cv.wait(min(left, 0.5))
            return self.responses.pop(cid)

    def close(self):
        if self.alive:
            try:
                self.proc.stdin.close()  # orderly shutdown
                self.proc.wait(5)
            except Exception:
                self.proc.terminate()


class Agent:
    def __init__(self, store: IndexStore, root: Path, runtime: Runtime | None = None):
        self.store = store
        self.root = root
        self.tools = Tools(store, root)
        self.runtime = runtime or Runtime()
        self.token = secrets.token_urlsafe(24)
        self.base_url: str | None = None  # set by the server once it knows its port
        self._pi: PiProcess | None = None
        self._run_lock = threading.Lock()
        self._auth_cache: tuple[float, bool] | None = None
        self._pi_key: str | None = None  # the key the running pi process was started with

    # -- status ------------------------------------------------------------------
    def _pi_env(self) -> dict:
        env = {**os.environ, "PI_SKIP_VERSION_CHECK": "1",
               "TRIGPOINT_URL": self.base_url or "", "TRIGPOINT_TOKEN": self.token}
        key = config.api_key()
        if key:
            env["ANTHROPIC_API_KEY"] = key
        if self.runtime.node:
            env["PATH"] = f"{Path(self.runtime.node).parent}{os.pathsep}{env.get('PATH', '')}"
        return env

    def _agent_dir(self) -> Path:
        # pi's own config/credentials dir. Isolated by default so the user's
        # global pi extensions never load here; point it at ~/.pi/agent to
        # reuse `pi auth login` credentials.
        d = Path(os.environ.get("TRIGPOINT_PI_AGENT_DIR") or config.home() / "pi-agent")
        d.mkdir(parents=True, exist_ok=True)
        return d

    def has_credentials(self) -> bool:
        if config.api_key():
            return True
        if self.runtime.state != "ready":
            return False
        if self._auth_cache and time.time() - self._auth_cache[0] < 30:
            return self._auth_cache[1]
        try:
            r = subprocess.run([str(self.runtime.node), str(self.runtime.cli), "--agent-dir", str(self._agent_dir()),
                                "auth", "check", "--model", config.model(), "--json"],
                               capture_output=True, text=True, timeout=20, env=self._pi_env())
            ok = r.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            ok = False
        self._auth_cache = (time.time(), ok)
        return ok

    def status(self) -> dict:
        return {
            "backend": "pi",
            "consented": config.has_consent(self.root),
            "runtime": self.runtime.snapshot(),
            "has_key": self.has_credentials(),
            "key_source": config.key_source(),
            "key_hint": config.key_hint(),
            "model": config.model(),
            "what_is_sent": WHAT_IS_SENT,
            "runtime_note": RUNTIME_NOTE,
        }

    # -- process -----------------------------------------------------------------
    def _argv(self) -> list[str]:
        ext = Path(str(resources.files("trigpoint").joinpath("pi_ext/trigpoint_tools.js")))
        prompt_file = Path(tempfile.mkdtemp(prefix="trigpoint-")) / "system.md"
        prompt_file.write_text(SYSTEM.format(overview=self.tools.overview_text()), encoding="utf-8")
        return [
            str(self.runtime.node), str(self.runtime.cli),
            "--mode", "rpc", "--no-session",
            "--agent-dir", str(self._agent_dir()),
            "--model", config.model(), "--thinking", "medium",
            "--no-extensions", "--extension", str(ext), "--no-mcp",
            "--no-skills", "--no-prompt-templates", "--no-themes", "--no-context-files",
            "--no-approve",  # ignore any .pi/ config shipped inside the analysed repo
            "--tools", ",".join(TOOL_NAMES),
            "--append-system-prompt", str(prompt_file),
        ]

    def set_key(self, key: str | None) -> None:
        """Save (or forget) the key; the next question starts pi with it."""
        config.save_api_key(key)
        self._auth_cache = None

    def _ensure_pi(self) -> PiProcess:
        key = config.api_key()
        if self._pi is not None and self._pi.alive and key != self._pi_key:
            self._pi.close()  # key changed (page or `trigpoint set-key`): restart with the new one
            self._pi = None
        if self._pi is None or not self._pi.alive:
            if self._pi is not None:
                self._pi.close()
            self._pi_key = key
            self._pi = PiProcess(self._argv(), self.root, self._pi_env())
            self._pi.send({"type": "get_state"}, timeout=60)  # waits until pi is up
        return self._pi

    def new_conversation(self) -> None:
        with self._run_lock:
            if self._pi and self._pi.alive:
                self._pi.send({"type": "new_session"})

    def shutdown(self) -> None:
        if self._pi:
            self._pi.close()

    # -- run -------------------------------------------------------------------
    def ask(self, question: str, focus: str | None = None) -> Iterator[dict]:
        """Send one message in the current conversation; yield UI events."""
        if not config.has_consent(self.root):
            raise AgentUnavailable("consent required before sending code to a model")
        if self.runtime.state != "ready":
            self.runtime.prepare_async()
            raise AgentUnavailable(f"agent 运行环境还没准备好：{self.runtime.detail or self.runtime.state}")
        if not self.has_credentials():
            raise AgentUnavailable("没有模型 API key：在页面“问答”里填写，或运行 trigpoint set-key")
        if not self._run_lock.acquire(blocking=False):
            raise AgentUnavailable("上一个问题还在回答中")
        try:
            pi = self._ensure_pi()
            while not pi.events.empty():  # drop leftovers from an earlier run
                pi.events.get_nowait()
            message = question if not focus else f"(The user is looking at `{focus}` on the map.)\n\n{question}"
            resp = pi.send({"type": "prompt", "message": message})
            if not resp.get("success"):
                yield {"type": "error", "message": resp.get("error", "pi 拒绝了这个请求")}
                return
            if (resp.get("data") or {}).get("disposition") == "handled":
                yield {"type": "done"}
                return
            yield from self._stream(pi)
        except AgentUnavailable as e:
            yield {"type": "error", "message": str(e)}
        finally:
            self._run_lock.release()

    def _stream(self, pi: PiProcess) -> Iterator[dict]:
        deadline = time.time() + RUN_TIMEOUT
        last_error = None  # pi retries some failures itself; report only the final one
        while True:
            try:
                ev = pi.events.get(timeout=1)
            except queue.Empty:
                if time.time() > deadline:
                    pi.send({"type": "abort"})
                    yield {"type": "error", "message": "回答超时，已中止"}
                    return
                continue
            t = ev.get("type")
            if t == "_exit":
                yield {"type": "error", "message": "pi 进程意外退出：" + " / ".join(pi.stderr_tail[-3:])}
                return
            if t == "message_update":
                a = ev.get("assistantMessageEvent") or {}
                if a.get("type") == "text_delta":
                    last_error = None
                    yield {"type": "text_delta", "delta": a.get("delta", "")}
            elif t == "tool_execution_start":
                yield {"type": "tool", "name": ev.get("toolName"), "input": ev.get("args") or {}}
            elif t == "message_end":
                m = ev.get("message") or {}
                if m.get("role") == "assistant" and m.get("stopReason") == "error":
                    last_error = m.get("errorMessage") or "模型调用出错"
            elif t == "auto_retry_start":
                yield {"type": "status", "text": f"模型调用失败，正在重试（{ev.get('attempt')}/{ev.get('maxAttempts')}）"}
            elif t == "agent_settled":
                if last_error:
                    yield {"type": "error", "message": last_error}
                yield {"type": "done", "aborted": bool(ev.get("aborted"))}
                return

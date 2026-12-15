"""The code-reading agent behind the Q&A panel, on the configured agent backend.

The backend (pi by default, Claude Code or Codex, picked on the page; see :mod:`trigpoint.backends`) gets
Trigpoint's read-only tools (search, symbol source, file ranges inside
the repo, grep, module dependencies) and ``tp_show_flow``, plugged in as a pi extension or an MCP
server that calls back into this server; its own tools (shell, edits, file
reads) are off. It runs in the repository with the user's own setup for
that agent (their and the repository's CLAUDE.md / AGENTS.md, memory, skills, and the MCP servers
they configured for it: their connectors, e.g. an issue tracker), as when they use it there
directly, so it answers the way their team works.
What reaches the model: the question, our system prompt, those instructions,
and what the tools return. The UI lists every tool call; ``tp_show_flow`` only
hands the page a flow to draw, and shows up as that card.
"""
from __future__ import annotations

import json
import re
import secrets
import threading
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path

from trigpoint import agent_tools, backends, chats, config, graph
from trigpoint.backends import Backend, BackendUnavailable, Session
from trigpoint.indexer.discover import iter_source_files
from trigpoint.indexer.store import IndexStore
from trigpoint.i18n import tr

MAX_SOURCE_LINES = 400
RUN_TIMEOUT = 15 * 60

WHAT_IS_SENT = (  # (Chinese, English): tr(*WHAT_IS_SENT)
    "问答由 {backend} 驱动，使用它自己的登录和模型，会把以下内容发给模型服务商："
    "你的问题；agent 通过只读工具读取的内容（符号名、调用关系、它主动打开的函数/类源码、"
    "仓库内文件片段和搜索结果，每次最多 400 行）；以及你平时给这个 agent 的说明，和你直接用它时一样"
    "（你自己和这个仓库里的 CLAUDE.md / AGENTS.md，连同它们引用的文件；你的记忆和 skills）。"
    "你给这个 agent 配好的 MCP 连接（例如 Jira）也能用：agent 可以调用它们的工具，发给它们的内容由那些服务收到，查到的结果也会发给模型。"
    "connector 的写操作（例如建工单、发消息）会直接执行，不会逐次问你，也可能被仓库里的说明文件引导去做，只在信得过的仓库里用。"
    "仓库自己的 agent 设置、hooks、skills、MCP 配置不会加载（Codex 只在你信任过这个仓库时读它的设置）。不会整体上传仓库，agent 自己不能执行命令或改文件，"
    "每次工具调用都会在界面上列出（agent 画的流程卡片本身就是那次调用）。同一个确认也用于 AI 解释：只有你选中或点开某个模块、目录时，才把它发给模型写摘要，摘要只看代码，不带这些说明。",
    "Q&A is driven by {backend}, with its own sign-in and model, and sends this to the model provider: "
    "your question, and what the agent reads through read-only tools (symbol names, calls, the function/class "
    "source it opens, file excerpts and search results from the repository, at most 400 lines each time); and the "
    "instructions you give this agent anyway, as when you use it directly (your own and this repository's "
    "CLAUDE.md / AGENTS.md with the files they include; your memory and skills). The MCP connections you set up "
    "for this agent (Jira, for example) work too: the agent can call their tools, those services receive what it "
    "sends them, and what they return goes to the model. A connector's write actions (creating a ticket, sending a "
    "message) run without asking you each time, and the repository's instruction files can steer the agent into "
    "them: use this only in repositories you trust. The repository's own agent "
    "settings, hooks, skills and MCP config are not loaded (Codex reads its settings only for a repository you have trusted). The repository is never uploaded as a whole, the agent itself cannot run "
    "commands or change files, and every tool call "
    "is listed on the page (a flow card the agent draws is that call itself). The same consent covers AI explanations: a module or directory is sent for a summary "
    "only when you select or open it, and summaries go from the code alone, without those instructions.",
)

RUNTIME_NOTE = (
    "电脑上没有 pi，所以 Trigpoint 会自己装一份：需要 Node.js ≥ 22.19，没有合适的 Node 就从 nodejs.org "
    "下载官方便携版（校验 SHA256），再按锁定版本安装 pi，全部放在 ~/.trigpoint/runtime，约 200 MB，只需一次。"
    "也可以自己装 pi（brew install pi-coding-agent），Trigpoint 会直接用它。",
    "There is no pi on this computer, so Trigpoint installs its own: it needs Node.js ≥ 22.19 and, without a "
    "suitable Node, downloads the official portable build from nodejs.org (SHA256 checked), then installs the "
    "pinned pi, all in ~/.trigpoint/runtime, about 200 MB, once. You can also install pi yourself "
    "(brew install pi-coding-agent) and Trigpoint will use it.",
)
LOCAL_PI_NOTE = (
    "用你电脑上的 pi {version}（{path}），以及它自己的配置、登录和默认模型。",
    "Uses the pi {version} on your computer ({path}), with its own settings, sign-in and default model.",
)


def runtime_note(backend) -> str:
    if backend.name != "pi":
        return ""
    snap = backend.runtime_snapshot()
    if snap.get("source") == "local":
        return tr(*LOCAL_PI_NOTE).format(version=snap.get("pi_version"), path=snap.get("pi_path"))
    return tr(*RUNTIME_NOTE) + (tr(f"（{snap['note']}）", f" ({snap['note']})") if snap.get("note") else "")

SYSTEM = """You are Trigpoint's code-reading agent. You help a developer understand one \
repository (Python, JavaScript, TypeScript, C and/or C++) through a code map. You cannot run commands or change files.
- Use the tp_* tools before answering, and ground every claim in what they return.
- You may also have the user's own connectors (MCP tools, e.g. their issue tracker or docs). Use them when \
the question needs what they hold, such as a ticket the user mentions; the code itself comes from the tp_* tools.
- Edges have tiers. "resolved" edges are proven by static analysis; "ambiguous" edges are \
name-matched candidates and may be wrong; "inferred" edges were guessed by Trigpoint's AI layer \
(their `evidence` gives the code line and reason) and may also be wrong: always say so when you use one. \
Say which tier a relationship comes from. If you \
conclude something the static edges do not show, label it clearly as your inference.
- Refer to code by its symbol id in backticks so the UI can link it: Python ids are dotted \
(`pkg.module.Class.method`); JS/TS ids are the file path plus `#` (`src/api/client.ts#Client.get`); C/C++ ids are the file path \
plus `#` and the C++ qualified name (`src/point.cpp#geo::Point::norm`).
- When the user asks how data or a request flows through the code, or what the steps of a process are, \
read the code first, then call tp_show_flow once with the steps in order. The user sees it as a card of \
clickable steps just above your text, so don't list every step again: explain what matters, and say when \
a hop rests on an ambiguous or inferred edge or on no static edge at all.
- Be concise. Answer in the language the user writes in.

Repository overview:
{overview}"""

TOOL_NAMES = agent_tools.QA_TOOL_NAMES
MAX_FLOW_STEPS = 20

AgentUnavailable = BackendUnavailable


FOCUS_LISTED = 30  # a select-all of a big repo must not flood the prompt


def focus_note(focus: Sequence[str]) -> str:
    """What the user has selected on the map, said before their question."""
    if not focus:
        return ""
    if len(focus) == 1:
        return f"(The user is looking at `{focus[0]}` on the map.)\n\n"
    ids = ", ".join(f"`{f}`" for f in focus[:FOCUS_LISTED])
    if len(focus) > FOCUS_LISTED:
        ids += f" and {len(focus) - FOCUS_LISTED} more (ask the user, or look them up, if they matter)"
    return (
        f"(The user has box-selected {len(focus)} blocks on the map: {ids}. "
        "A question about \"these\" means this set; look up how they link to each other before answering.)\n\n"
    )


# --------------------------------------------------------------------------- #
# tools (executed here, called by the pi extension over HTTP)
# --------------------------------------------------------------------------- #


class Tools:
    def __init__(self, store: IndexStore, root: Path):
        self.store = store
        self.root = root
        self._flows: list[dict] = []  # checked flow cards, until the Q&A stream picks them up
        self._flows_lock = threading.Lock()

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

    def show_flow(self, title: str, steps: list) -> str:
        """Check a flow against the index and queue it for the Q&A panel as a card."""
        if not isinstance(steps, list) or not 2 <= len(steps) <= MAX_FLOW_STEPS:
            return json.dumps({"error": f"give 2 to {MAX_FLOW_STEPS} steps"})
        bad = [i for i, s in enumerate(steps) if not (isinstance(s, dict) and isinstance(s.get("id"), str))]
        if bad:
            return json.dumps({"error": f"steps {bad} are not objects with a string id; nothing was shown: call "
                                        "tp_show_flow again with every step as {\"id\": ..., \"note\": ...}"})
        unknown = []
        found = []
        for s in steps:
            sid = s["id"].strip().strip("`")
            sym = self.store.symbol(sid)
            if sym is None:
                name = re.split(r"[.#:/]", sid)[-1]
                unknown.append({"id": sid, "did_you_mean": [h["id"] for h in graph.search(self.store, name, limit=3)]})
                continue
            found.append({"id": sid, "note": str(s.get("note") or "").strip(), "name": sym["name"],
                          "kind": sym["kind"], "file": sym["file"], "line": sym["line"]})
        if unknown:
            return json.dumps({"error": "unknown symbol ids: nothing was shown; call tp_show_flow again with ids "
                                        "from the tp_* tools", "unknown": unknown}, ensure_ascii=False)
        hops = [graph.flow_hop(self.store, a["id"], b["id"]) for a, b in zip(found, found[1:])]
        with self._flows_lock:
            self._flows.append({"type": "flow", "title": str(title).strip(), "steps": found, "hops": hops})
        unverified = [f"{found[i]['id']} -> {found[i + 1]['id']}" for i, h in enumerate(hops) if h["kind"] == "none"]
        return json.dumps({"shown": True, "hops": hops, "no_static_edge": unverified}, ensure_ascii=False)

    def take_flows(self) -> list[dict]:
        with self._flows_lock:
            flows, self._flows = self._flows, []
        return flows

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
# the Q&A agent, on whichever backend is configured
# --------------------------------------------------------------------------- #

class Agent:
    """The Q&A: one live agent session, and the history of every chat (:mod:`trigpoint.chats`).

    The session holds one chat's context at a time. Asking in another chat, or in the same chat
    after the session was replaced (another agent, model or effort, or a restart), starts the
    session over with that chat's earlier turns replayed in short."""

    def __init__(self, store: IndexStore, root: Path, history: chats.ChatStore, backend: Backend | None = None,
                 revision: Callable[[], str] = lambda: ""):
        self.store = store
        self.root = root
        self.tools = Tools(store, root)
        self.history = history
        self.revision = revision  # the code's version (git commit) a turn was answered on
        self.backend = backend or backends.make()
        self.token = secrets.token_urlsafe(24)
        self.base_url: str | None = None  # set by the server once it knows its port
        self._session: Session | None = None
        self._chat: str | None = None  # the chat whose context the session holds; None: none yet
        self._answering: Session | None = None  # the session giving an answer now: what stop() stops
        self._run_lock = threading.Lock()  # one question at a time
        self._state_lock = threading.Lock()  # backend and session swap together (held while a session opens)

    @property
    def runtime(self):
        """The pi runtime (Node + pi), for the pi backend; None for others."""
        return getattr(self.backend, "runtime", None)

    # -- status ------------------------------------------------------------------
    def has_credentials(self) -> bool:
        return self.backend.has_credentials()

    def status(self) -> dict:
        return {
            "backend": self.backend.name,
            "backend_label": self.backend.label,
            "backends": [{"name": n, "label": backends.LABELS[n]} for n in backends.NAMES],
            "chosen_model": self.backend.chosen_model(),
            "default_model": self.backend.default_model(),
            "chosen_effort": config.agent_pick(self.backend.name)["effort"],
            "consented": config.has_consent(self.root),
            "runtime": self.backend.runtime_snapshot(),
            "logged_in": self.has_credentials(),
            "login_hint": self.backend.login_hint(),
            "model": self.backend.model(),
            "what_is_sent": tr(*WHAT_IS_SENT).format(backend=self.backend.label),
            "runtime_note": runtime_note(self.backend),
        }

    def forget_auth(self) -> None:
        forget = getattr(self.backend, "forget_auth", None)
        if forget:
            forget()

    # -- session -----------------------------------------------------------------
    def _ensure_session(self) -> tuple[Session, Backend]:
        """The session, and the backend it runs on (both read together: the user may switch meanwhile)."""
        with self._state_lock:
            return self._open_if_needed(), self.backend

    def _open_if_needed(self) -> Session:
        if self._session is None:
            system = SYSTEM.format(overview=self.tools.overview_text())
            callback = (self.base_url, self.token) if self.base_url else None
            # model and effort: what the user picked for this backend
            # in the repository, with the user's own instructions for the agent (CLAUDE.md, AGENTS.md,
            # memory, skills, connectors): it answers the way their team works; it can't run commands or edit files
            self._session = self.backend.open_session(system=system, tools=TOOL_NAMES,
                                                      cwd=self.root, callback=callback, user_context=True)
        return self._session

    def use(self, backend: Backend) -> None:
        """Switch to ``backend`` (or restart on the same one with a new model/effort): the current
        conversation ends; one still being answered is stopped."""
        with self._state_lock:  # not the run lock: that one is held for a whole answer
            session, self.backend, self._session, self._chat = self._session, backend, None, None
        if session is not None:
            session.abort()  # a running answer ends now
            # in the background: an agent can take seconds to quit
            threading.Thread(target=session.close, daemon=True, name="trigpoint-close-session").start()

    def stop(self) -> None:
        """Stop the answer being given; the conversation goes on (the next question sees it)."""
        with self._state_lock:
            session = self._answering
        if session is not None:
            session.abort()

    def shutdown(self) -> None:
        if self._session is not None:
            self._session.close()

    # -- run -------------------------------------------------------------------
    def ask(self, question: str, focus: Sequence[str] = (), chat: str | None = None) -> Iterator[dict]:
        """Ask in ``chat`` (None, or one that is gone: a new chat); yield UI events, first
        ``{"type": "chat", "id": ...}``. The turn is kept in the history as it is answered."""
        if not config.has_consent(self.root):
            raise AgentUnavailable("consent required before sending code to a model")
        if not self.backend.ready():
            self.backend.prepare_async()
            snap = self.backend.runtime_snapshot()
            raise AgentUnavailable(tr(f"agent 运行环境还没准备好：{snap.get('detail') or snap.get('state')}",
                                     f"The agent runtime is not ready yet: {snap.get('detail') or snap.get('state')}"))
        if not self.has_credentials():
            raise AgentUnavailable(self.backend.login_hint()
                                   or tr(f"{self.backend.label} 还没有能用的模型：先登录", f"{self.backend.label} has no usable model yet: sign in first"))
        if not self._run_lock.acquire(blocking=False):
            raise AgentUnavailable(tr("上一个问题还在回答中", "The previous question is still being answered"))
        try:
            try:
                session, backend = self._ensure_session()
            except BackendUnavailable as e:
                yield {"type": "error", "message": str(e)}
                return
            # the turn first, in its chat: a new one if it was none or is gone
            chat, seq = self.history.start_turn(chat, question, list(focus), backend.label, backend.model(),
                                                self.revision())
            shown: list[dict] = []
            try:
                yield {"type": "chat", "id": chat}  # the page may wait a while before it asks for more
                with self._state_lock:
                    # the chat the agent still has: none on a session swapped meanwhile (use()), or one
                    # whose process died or was never asked anything
                    current = self._session is session
                    held = self._chat if current and session.holds_context() else None
                    if current:
                        self._chat = chat
                        self._answering = session  # a stop from here on stops it, during a reset too
                replay = ""
                if current and held != chat:
                    if held is not None:
                        session.reset()  # it holds another chat
                    replay = chats.replay(self.history.turns(chat)[:seq])  # the turns before this one
                    with self._state_lock:
                        current = self._session is session  # still, after a reset that can take a while
                if not current:  # another agent, model or effort was picked just now: this one is closing
                    shown.append({"type": "done", "aborted": True})
                    yield shown[-1]
                    return
                for ev in self._answer(session, f"{replay}{focus_note(focus)}{question}"):
                    if ev["type"] == "done":
                        with self._state_lock:
                            self._answering = None  # a stop from now on is for nothing: the answer is in
                    shown.append(ev)
                    yield ev
            finally:  # also when the page goes away mid-answer
                with self._state_lock:
                    self._answering = None
                    replaced = self._session is not session
                finished = bool(shown) and shown[-1]["type"] == "done"
                self.history.end_turn(chat, seq, shown, not finished or bool(shown[-1].get("aborted")))
                if not finished:
                    self._drop(session)
                elif replaced:  # another agent, model or effort was picked: close it (again: a prompt
                    # or reset may have started its process after use() closed it)
                    threading.Thread(target=session.close, daemon=True, name="trigpoint-close-session").start()
        finally:
            self._run_lock.release()

    def _drop(self, session: Session) -> None:
        """An answer that never ended (the page went away mid-answer): stop it and let the next
        question start a new session, which replays the chat, rather than meet the leftovers."""
        with self._state_lock:
            if self._session is session:  # else already replaced (use()): closed again all the same, as a
                self._session, self._chat = None, None  # prompt may have started its process since
        session.abort()
        threading.Thread(target=session.close, daemon=True, name="trigpoint-close-session").start()

    def _answer(self, session: Session, message: str) -> Iterator[dict]:
        self.tools.take_flows()  # none left from an answer that was stopped
        for ev in session.prompt(message, timeout=RUN_TIMEOUT):
            # a flow the agent showed: its card goes where the call was, as soon as it is checked
            yield from self.tools.take_flows()
            if ev["type"] in ("usage", "tool_end"):
                continue  # the Q&A panel shows calls as they start
            if ev["type"] == "tool":
                if ev["name"] == agent_tools.SHOW_FLOW:
                    continue  # the card is the call
                ev = {"type": "tool", "name": ev["name"], "input": ev["input"]}
            yield ev

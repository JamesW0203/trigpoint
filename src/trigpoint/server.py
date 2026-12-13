"""Local HTTP server: JSON API + the prebuilt web UI + the agent endpoint."""
from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from importlib import resources
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    PlainTextResponse,
    StreamingResponse,
)
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from trigpoint import __version__, ai, backends, chats, config, graph
from trigpoint import precise
from trigpoint.adapters.git_cli import GitCli
from trigpoint.adapters.github_cli import GhPullRequests
from trigpoint.adapters.plain_directory import PlainDirectory
from trigpoint.agent import Agent, AgentUnavailable
from trigpoint.i18n import tr
from trigpoint.indexer import IndexStore, file_signature, index_repository, python_ast
from trigpoint.precise import Precise
from trigpoint.workspace.model import (
    ChangeStatus,
    Comparison,
    NotARepository,
    PullRequestsUnavailable,
    SymbolSpan,
    UncommittedChanges,
    WorkspaceError,
)
from trigpoint.workspace.use_cases import Workspace

WEB_DIST = Path(str(resources.files("trigpoint"))) / "web" / "dist"

NOT_BUILT = """<!doctype html><meta charset=utf-8><title>Trigpoint</title>
<body style="font:15px system-ui;padding:40px;max-width:640px">
<h2>Trigpoint 服务已启动，但前端没有打包</h2>
<p>你装的是没有前端产物的源码版本。在仓库里运行 <code>cd web && npm install && npm run build</code>
后重启即可。API 已可用：<a href="/api/status">/api/status</a></p>
<h2>Trigpoint is running, but its web page was not built</h2>
<p>This is a source install without the built page. In the repository run <code>cd web && npm install && npm run build</code>,
then restart. The API works: <a href="/api/status">/api/status</a></p></body>"""


class Ask(BaseModel):
    question: str
    focus: list[str] = []  # what is selected on the map: one block, or a box selection
    chat: str | None = None  # the chat it goes on; None: a new one


class RenameChat(BaseModel):
    title: str


class Lang(BaseModel):
    lang: str


class Choose(BaseModel):
    backend: str
    model: str | None = None  # None: the agent's own default
    effort: str | None = None


class Explain(BaseModel):
    id: str
    again: bool = False  # retry after a failure


class Edit(BaseModel):
    """Lines ``start``..``end`` of ``file`` read ``old`` on the page; write ``text`` in their place."""
    file: str
    start: int
    end: int
    old: str
    text: str


class SwitchBranch(BaseModel):
    name: str  # as the branch list names it: "main", or "origin/feature" for a remote branch


class Project:
    """One analysed repository: its index, the agent over it, and its files and branches."""

    def __init__(self, root: Path):
        self.root = root.resolve()
        git = GitCli.open(self.root)
        self.workspace = Workspace(files=git or PlainDirectory(self.root), vcs=git,
                                   pull_requests=GhPullRequests(self.root) if git else None)
        self.store = IndexStore(config.project_dir(self.root) / "index.db")
        self.agent = Agent(self.store, self.root, chats.ChatStore(config.project_dir(self.root) / "chats.db"),
                           revision=self.commit)
        self.precise = Precise(self.root, self.store, config.project_dir(self.root))
        # same backend as the Q&A, its own sessions; asked about one module or directory at a time
        self.ai = ai.AiLayer(self.root, self.store, config.project_dir(self.root), backend=self.agent.backend,
                             fresh=self.ensure_index)
        self.precise.on_done = self.ai.refresh  # SCIP may settle sites the AI had picked
        self._shown = False  # cached AI explanations go on the map once the index is known to be current
        if config.has_consent(self.root):
            self.agent.backend.prepare_async()  # pi: no-op once Node + pi are installed
        self._reindex_lock = threading.Lock()
        self._backends = {self.agent.backend.name: self.agent.backend}  # one each: they cache what they probed
        self._choose_lock = threading.Lock()

    def commit(self) -> str:
        """HEAD's short hash; empty outside git or when git can't say."""
        try:
            state = self.workspace.state()
        except WorkspaceError:
            return ""
        return state.commit if state else ""

    def backend(self, name: str) -> backends.Backend:
        if name not in self._backends:
            self._backends[name] = backends.make(name)
        return self._backends[name]

    def choose_agent(self, name: str, model: str | None, effort: str | None) -> None:
        """The user picked an agent, model and effort: the Q&A and the AI layer move to it now."""
        with self._choose_lock:
            backend = self.backend(name)
            config.choose_agent(name, model, effort)
            self.agent.use(backend)  # a new model or effort needs a new session too
            self.ai.set_backend(backend)
        if config.has_consent(self.root):
            backend.prepare_async()

    def ensure_index(self, force: bool = False, progress=None) -> bool:
        """Re-index when any source file changed. Returns True if it re-indexed."""
        with self._reindex_lock:
            if not force and self.store.is_fresh(file_signature(self.root)):
                if not self._shown:
                    self._shown = True
                    self.ai.refresh()  # cached explanations of unchanged code, re-checked against the index
                return False
            self.store.replace(index_repository(self.root, progress=progress))
            self.precise.state = "idle"
            self._shown = True
            self.ai.refresh()  # cached explanations for unchanged code come back at once
            return True

    def start_precise(self) -> None:
        """Run the SCIP pass in the background if the user turned it on."""
        if precise.enabled():
            self.precise.start()

    def symbol_spans(self, files: list[str]) -> list[SymbolSpan]:
        """Where the indexed classes and functions of these files are."""
        spans = []
        for i in range(0, len(files), 500):  # SQLite caps the number of parameters
            chunk = files[i:i + 500]
            rows = self.store.query("SELECT id, file, line, end_line FROM symbols WHERE kind != 'module' "
                                    f"AND file IN ({','.join('?' * len(chunk))})", tuple(chunk))
            spans += [SymbolSpan(r["id"], r["file"], r["line"], r["end_line"]) for r in rows]
        texts: dict[str, list[str]] = {}
        starts: dict[str, dict[int, int]] = {}
        for f in {sp.file for sp in spans}:
            try:
                text = (self.root / f).read_text("utf-8", errors="replace")
            except OSError:
                continue
            texts[f] = text.split("\n")  # not splitlines(): a form feed in code is not a line break
            if f.endswith((".py", ".pyi")):  # a Python definition starts at its first decorator (the index keeps the def line)
                starts[f] = python_ast.decorated_starts(text)

        def placed(sp: SymbolSpan) -> SymbolSpan:
            lines = texts.get(sp.file)
            if lines is None:
                return sp
            first = lines[sp.line - 1] if 0 < sp.line <= len(lines) else ""
            return replace(sp, line=starts.get(sp.file, {}).get(sp.line, sp.line), indent=len(first) - len(first.lstrip()))
        return [placed(sp) for sp in spans]

    def workspace_payload(self) -> dict:
        state = self.workspace.state()
        return {
            "repository": self.workspace.is_repository,
            "branch": state.branch if state else None,
            "commit": state.commit if state else "",
            "uncommitted": state.uncommitted if state else [],
            "files": self.workspace.files(),
        }


@contextmanager
def _workspace_errors() -> Iterator[None]:
    """Version-control failures as HTTP errors whose detail the page shows as it is."""
    try:
        yield
    except UncommittedChanges as e:
        raise HTTPException(409, str(e)) from e
    except PullRequestsUnavailable as e:
        raise HTTPException(503, str(e)) from e
    except (NotARepository, WorkspaceError) as e:
        raise HTTPException(400, str(e)) from e


def _comparison_payload(comparison: Comparison, symbols: dict[str, ChangeStatus]) -> dict:
    return {
        "base": comparison.base,
        "head": comparison.head,
        "merge_base": comparison.merge_base,
        "files": [{"path": c.path, "status": c.status, "old_path": c.old_path,
                   "added": c.added_lines, "deleted": c.deleted_lines} for c in comparison.files],
        "symbols": symbols,
    }


def _require_local_header(request: Request) -> None:
    # A custom header forces a CORS preflight, which this server never grants,
    # so other web pages in the browser can't trigger POSTs (e.g. agent calls).
    if request.headers.get("x-trigpoint") != "1":
        raise HTTPException(403, "missing X-Trigpoint header")


def create_app(project: Project) -> FastAPI:
    app = FastAPI(title="Trigpoint", version=__version__, docs_url=None, redoc_url=None)
    app.router.on_shutdown.append(project.agent.shutdown)
    app.router.on_shutdown.append(project.ai.close)  # don't hold Ctrl+C up on requests in flight
    # Only answer to localhost names (guards against DNS rebinding).
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "[::1]"])

    shown_lang = [config.language()]

    def follow_language() -> None:
        """After a language change (the page's switch, or `trigpoint --lang` while this runs), the
        map's AI notes follow it. (Not the agent's sign-in check: re-running it would hold status
        requests up while pi starts; a message it gave keeps its language until the next check.)"""
        if config.language() != shown_lang[0]:
            shown_lang[0] = config.language()
            project.ai.refresh()

    @app.get("/api/status")
    def status():
        follow_language()
        return {"version": __version__, "root": str(project.root), "name": project.root.name,
                "summary": project.store.summary(), "agent": project.agent.status(),
                "precise": project.precise.status(), "ai": project.ai.status(), "lang": config.language()}

    @app.post("/api/agent/recheck")
    def agent_recheck(request: Request):
        """"I've logged in now": ask the backend again instead of using its cached answer."""
        _require_local_header(request)  # it starts pi processes: not for other pages to trigger
        project.agent.forget_auth()
        return {"agent": project.agent.status()}

    @app.get("/api/agent/catalog")
    def agent_catalog(backend: str, request: Request):
        """What can be picked for one agent: its models and efforts, and what was picked last."""
        _require_local_header(request)  # it starts the agent to ask it: not for other pages to trigger
        if backend not in backends.NAMES:
            raise HTTPException(404, "unknown agent")
        b = project.backend(backend)
        return {"backend": backend, "ready": b.ready(), "detail": b.runtime_snapshot().get("detail") or "",
                "catalog": b.catalog() if b.ready() else {"models": [], "efforts": list(b.efforts),
                                                          "default_effort": b.default_effort},
                "chosen": config.agent_pick(backend)}

    @app.post("/api/agent/choose")
    def agent_choose(body: Choose, request: Request):
        _require_local_header(request)
        if body.backend not in backends.NAMES:
            raise HTTPException(400, "unknown agent")
        project.choose_agent(body.backend, (body.model or "").strip() or None, (body.effort or "").strip() or None)
        return {"agent": project.agent.status(), "ai": project.ai.status()}

    @app.get("/api/overview")
    def overview(base: str = ""):
        """The map; with ``base``, also what the current code changes against it (and the source
        files it deleted, put back on the map)."""
        if not base:
            return graph.overview(project.store)
        with _workspace_errors():
            comparison, symbols = project.workspace.compare(base, project.symbol_spans)
        deleted = [(c.path, c.deleted_lines) for c in comparison.files if c.status == "deleted"]
        return {**graph.overview(project.store, deleted), "comparison": _comparison_payload(comparison, symbols)}

    # -- files, branches and pull requests (the explorer) -------------------------
    @app.get("/api/workspace")
    def workspace():
        with _workspace_errors():
            return project.workspace_payload()

    @app.get("/api/file")
    def file(path: str, ref: str = ""):
        """Any file of the tree, for the side panel; with ``ref``, as it was there (a deleted file)."""
        with _workspace_errors():
            text = project.workspace.read_file(path, ref or None)
        return {"path": text.path, "text": text.text, "reason": text.reason}

    @app.get("/api/branches")
    def branches():
        with _workspace_errors():
            return {"branches": [vars(b) for b in project.workspace.branches()]}

    @app.post("/api/branches/switch")
    def switch_branch(body: SwitchBranch, request: Request):
        _require_local_header(request)  # it changes the user's working tree
        with _workspace_errors():
            project.workspace.switch_branch(body.name)
        project.ensure_index()
        project.start_precise()
        return {"workspace": project.workspace_payload(), "summary": project.store.summary()}

    @app.get("/api/pull-requests")
    def pull_requests(request: Request):
        _require_local_header(request)  # it runs gh against GitHub: not for other pages to trigger
        with _workspace_errors():
            return {"pull_requests": [vars(p) for p in project.workspace.pull_requests()]}

    @app.post("/api/pull-requests/{number}/open")
    def open_pull_request(number: int, request: Request):
        """Check out the pull request's branch; the page then compares it with ``base``."""
        _require_local_header(request)
        with _workspace_errors():
            pr, base = project.workspace.open_pull_request(number)
        project.ensure_index()
        project.start_precise()
        return {"pull_request": vars(pr), "base": base, "workspace": project.workspace_payload(),
                "summary": project.store.summary()}

    @app.get("/api/source/{file:path}")
    def source(file: str):
        """A whole file, for the code level of the map (each block shows its own lines of it)."""
        known = project.store.query("SELECT 1 FROM symbols WHERE kind='module' AND file=? LIMIT 1", (file,))
        if not known:
            raise HTTPException(404, f"unknown file {file}")
        try:
            text = graph.read_source(project.root, file)
        except (OSError, ValueError) as e:
            raise HTTPException(404, str(e)) from e
        return {"file": file, "text": text, "links": graph.file_links(project.store, file)}

    @app.get("/api/callers/{sid:path}")
    def callers(sid: str):
        """Every call site that may lead to a symbol, for "who calls this" on the code level."""
        if not project.store.symbol(sid):
            raise HTTPException(404, f"unknown symbol {sid}")
        return graph.callers_of(project.store, sid)

    @app.post("/api/source/edit")
    def edit_source(body: Edit, request: Request):
        """The code level's editor saves a block: write it into the working-tree file (no commit),
        then re-index, so the map and its line numbers follow the new code."""
        _require_local_header(request)
        known = project.store.query("SELECT 1 FROM symbols WHERE kind='module' AND file=? LIMIT 1", (body.file,))
        if not known:
            raise HTTPException(404, f"unknown file {body.file}")
        try:
            graph.replace_lines(project.root, body.file, body.start, body.end, body.old, body.text)
        except graph.EditConflict as e:
            raise HTTPException(409, tr("这段代码在别处被改过了，没有保存。", "This code was changed elsewhere, so it was not saved.")) from e
        except UnicodeDecodeError as e:
            raise HTTPException(422, tr(f"{body.file} 不是 UTF-8 文本，不能在这里改",
                                        f"{body.file} is not UTF-8 text and cannot be edited here")) from e
        except (OSError, ValueError) as e:
            raise HTTPException(404, str(e)) from e
        project.ensure_index(force=True)  # it did change, even where the mtime is too coarse to tell
        project.start_precise()
        return {"indexed_at": project.store.summary()["indexed_at"]}

    @app.get("/api/symbol/{sid:path}")
    def symbol(sid: str):
        d = graph.symbol_detail(project.store, project.root, sid)
        if d is None:
            raise HTTPException(404, f"unknown symbol {sid}")
        return d

    @app.get("/api/search")
    def search(q: str = ""):
        return graph.search(project.store, q)

    @app.post("/api/reindex")
    def reindex(request: Request):
        _require_local_header(request)
        changed = project.ensure_index()
        project.start_precise()
        return {"reindexed": changed, "summary": project.store.summary()}

    @app.post("/api/ai/explain")
    def ai_explain(body: Explain, request: Request):
        """Explain the module (or directory) the user selected or opened, or follow that request.
        Never blocks on the model: the answer lands in the background and the next call returns it."""
        _require_local_header(request)
        try:
            return project.ai.explain(body.id, again=body.again)
        except KeyError:
            raise HTTPException(404, f"unknown id {body.id}") from None

    @app.post("/api/lang")
    def set_lang(request: Request, body: Lang):
        """The page's 中/EN switch: one language for the page, the messages, the command line and AI summaries."""
        _require_local_header(request)
        if body.lang not in config.LANGS:
            raise HTTPException(400, f"lang must be one of {', '.join(config.LANGS)}")
        config.set_language(body.lang)
        follow_language()
        return {"lang": config.language()}

    @app.post("/api/precise/enable")
    def precise_enable(request: Request):
        _require_local_header(request)
        precise.set_enabled(True)
        project.precise.start(force=True)
        return project.precise.status()

    @app.post("/api/agent/consent")
    def consent(request: Request):
        _require_local_header(request)
        config.grant_consent(project.root)
        project.agent.backend.prepare_async()  # pi: fetch Node/pi in the background if needed
        return project.agent.status()

    @app.get("/api/chats")
    def list_chats(request: Request):
        """The Q&A history of this repository, the latest chat first."""
        _require_local_header(request)
        return {"chats": project.agent.history.list()}

    @app.get("/api/chats/{cid}")
    def get_chat(cid: str, request: Request):
        """One chat as it was answered, and the code's version now (to flag turns answered on other code)."""
        _require_local_header(request)
        chat = project.agent.history.get(cid)
        if chat is None:
            raise HTTPException(404, f"no chat {cid}")
        return {**chat, "commit": project.commit()}

    @app.post("/api/chats/{cid}/rename")
    def rename_chat(cid: str, body: RenameChat, request: Request):
        _require_local_header(request)
        if not project.agent.history.rename(cid, body.title):
            raise HTTPException(404, f"no chat {cid}")
        return {"ok": True}

    @app.delete("/api/chats/{cid}")
    def delete_chat(cid: str, request: Request):
        _require_local_header(request)
        if not project.agent.history.delete(cid):
            raise HTTPException(404, f"no chat {cid}")
        return {"ok": True}

    @app.post("/api/agent/stop")
    def stop_answer(request: Request):
        _require_local_header(request)
        project.agent.stop()
        return {"ok": True}

    @app.post("/api/agent/tool/{name}")
    async def agent_tool(name: str, request: Request):
        # Called by the pi extension, not the browser.
        if request.headers.get("x-trigpoint-token") != project.agent.token:
            raise HTTPException(403, "bad token")
        args = await request.json()
        result = await run_in_threadpool(project.agent.tools.call, name, args if isinstance(args, dict) else {})
        return PlainTextResponse(result)

    @app.post("/api/agent/ask")
    def ask(body: Ask, request: Request):
        _require_local_header(request)
        if len(body.focus) == 1:
            try:
                project.ai.explain(body.focus[0])  # a question about it asks for its explanation too
            except KeyError:
                pass
        try:
            events = project.agent.ask(body.question, body.focus, body.chat)
            first = next(events)  # surface setup errors as HTTP errors
        except AgentUnavailable as e:
            raise HTTPException(409, str(e)) from e
        except StopIteration:
            first, events = None, (e for e in ())

        def stream():
            try:
                if first is not None:
                    yield f"data: {json.dumps(first, ensure_ascii=False)}\n\n"
                for ev in events:
                    yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
            except Exception as e:  # keep the stream well-formed for the UI
                yield f"data: {json.dumps({'type': 'error', 'message': repr(e)})}\n\n"
            finally:
                events.close()  # the page went away mid-answer: the agent stops it and keeps the turn

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache"})

    # -- web UI ------------------------------------------------------------------
    @app.get("/{path:path}", include_in_schema=False)
    def web(path: str):
        if path.startswith("api/"):
            raise HTTPException(404)
        index = WEB_DIST / "index.html"
        if not index.exists():
            return HTMLResponse(NOT_BUILT)
        candidate = (WEB_DIST / path).resolve()
        if path and candidate.is_file() and WEB_DIST.resolve() in candidate.parents:
            return FileResponse(candidate)
        # always asked again: a page from an older trigpoint (on the same port) would load old assets;
        # the assets themselves have hashed names and can be cached
        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    return app

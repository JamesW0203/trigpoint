"""Local HTTP server: JSON API + the prebuilt web UI + the agent endpoint."""
from __future__ import annotations

import json
import threading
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

from trigpoint import __version__, ai, backends, config, graph
from trigpoint import precise
from trigpoint.agent import Agent, AgentUnavailable
from trigpoint.indexer import IndexStore, file_signature, index_repository
from trigpoint.precise import Precise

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


class Lang(BaseModel):
    lang: str


class Choose(BaseModel):
    backend: str
    model: str | None = None  # None: the agent's own default
    effort: str | None = None


class Explain(BaseModel):
    id: str
    again: bool = False  # retry after a failure


class Project:
    """One analysed repository: its index and the agent over it."""

    def __init__(self, root: Path):
        self.root = root.resolve()
        self.store = IndexStore(config.project_dir(self.root) / "index.db")
        self.agent = Agent(self.store, self.root)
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
    def overview():
        return graph.overview(project.store)

    @app.get("/api/source/{file:path}")
    def source(file: str):
        """A whole file, for the code level of the map (each block shows its own lines of it)."""
        known = project.store.query("SELECT 1 FROM symbols WHERE kind='module' AND file=? LIMIT 1", (file,))
        if not known:
            raise HTTPException(404, f"unknown file {file}")
        try:
            return {"file": file, "text": graph.read_source(project.root, file)}
        except (OSError, ValueError) as e:
            raise HTTPException(404, str(e)) from e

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

    @app.post("/api/agent/new")
    def new_conversation(request: Request):
        _require_local_header(request)
        project.agent.new_conversation()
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
            events = project.agent.ask(body.question, body.focus)
            first = next(events)  # surface setup errors as HTTP errors
        except AgentUnavailable as e:
            raise HTTPException(409, str(e)) from e
        except StopIteration:
            first, events = None, iter(())

        def stream():
            if first is not None:
                yield f"data: {json.dumps(first, ensure_ascii=False)}\n\n"
            try:
                for ev in events:
                    yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
            except Exception as e:  # keep the stream well-formed for the UI
                yield f"data: {json.dumps({'type': 'error', 'message': repr(e)})}\n\n"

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
        return FileResponse(index)

    return app
